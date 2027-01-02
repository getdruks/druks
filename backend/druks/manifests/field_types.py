"""The types of a field, an input and an output of a manifest file. Each type is one class,
which says all that Druks does in its own way with a value of that type."""

import math
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, ClassVar

import pydantic
import pydantic_core
from sqlalchemy import ColumnElement, ForeignKey, Numeric, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from druks import ui
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.core.utils.time import ensure_utc, format_time
from druks.files import File, FileField
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.models import snake_name

from . import constants, schemas
from .contracts import StoredFile, named
from .exceptions import RowRefusedError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from druks.apps import App
    from druks.services import Service

    from . import spec
    from .cells import FieldColumn, ValueCells
    from .datastructures import BodyEntry
    from .forms import FormFields
    from .models import RecordRow


class Number(TypeDecorator):
    """The column of a ``number`` field. It gives a whole number as an int and each
    other number as a float, so 12 stays 12 and 1.5 stays 1.5."""

    impl = Numeric
    cache_ok = True

    def process_result_value(self, value: Decimal | None, dialect: object) -> int | float | None:
        # Zero is a number of the column, so only None means that it is empty.
        # ast-grep-ignore: rule-2
        if value is None:
            return value
        return int(value) if value == value.to_integral_value() else float(value)


class Many(TypeDecorator):
    impl = JSONB
    cache_ok = True

    @property
    def python_type(self) -> type:
        return list

    def process_bind_param(self, value: list | None, dialect: object) -> list:
        return value or []


class Times(Many):
    """The column of a ``many`` field of the type ``time``. Postgres keeps the list as
    JSON, which holds each time as its text in UTC, and Python reads each text back as a
    time. So the list that Druks writes equals the list that it reads."""

    cache_ok = True

    def process_bind_param(self, value: list[datetime | None] | None, dialect: object) -> list:
        return [time and ensure_utc(time).astimezone(UTC).isoformat() for time in value or []]

    def process_result_value(self, value: list[str | None], dialect: object) -> list:
        return [time and datetime.fromisoformat(time) for time in value]


class FieldType:
    """What Druks does with a value of ``entry``, a field, an input or an output. This class
    does what each type does that has no way of its own: the value is a text. Each subclass
    is one type and holds only what it does in another way.

    ``Entry.get_type`` gives the type of an entry, and ``records`` are the records that the
    entry can name. Nothing may store it on a part of a file: a type can be the name of a
    record or the slug of a service, and the services change while Druks runs.

    ``many``, ``choices`` and ``fields`` are no types. They change what an entry of any type
    holds. With ``many``, a value is a list of the values of the type, and ``single`` names
    the types that refuse it. ``choices`` limits a type with ``holds_text`` to a few texts.
    An entry with ``fields`` holds objects, and its own type is ``UntypedType``."""

    # The name that a file gives the type. A record or a service names the other types.
    name: ClassVar[str] = ""
    # What a value holds, in words, for a type that refuses ``many``.
    single: ClassVar[str] = ""
    # Whether ``choices`` and ``maxLength`` can limit the value.
    holds_text: ClassVar[bool] = True
    # The limit of a text with no ``maxLength``.
    max_length: ClassVar[int | None] = None
    # Whether ``minimum`` and ``maximum`` can limit the value.
    has_range: ClassVar[bool] = False
    # Whether the value is one text, number, true or false, or time, which a line can show.
    is_plain: ClassVar[bool] = False
    # Whether the value is a long text, which no cell of a list holds and no list of rows
    # answers. An instruction keeps such an output as the document of its call.
    is_document: ClassVar[bool] = False
    # Whether a person can write over the text in the question of an approval.
    is_prose: ClassVar[bool] = False
    # Whether the value can stand under a point of a chart.
    is_category: ClassVar[bool] = False
    # Whether the value can be the title of a row.
    can_title: ClassVar[bool] = False
    # Whether the type fits a key that Druks makes from a title.
    can_be_made_from_title: ClassVar[bool] = False
    # Whether an approval can cover the value.
    can_be_approved: ClassVar[bool] = False
    # Whether the value names a person.
    is_person: ClassVar[bool] = False
    # Whether a person, a step or an agent gives the value. Druks fills each other type
    # itself, so only a field of a record has such a type.
    is_given: ClassVar[bool] = True
    # Whether an event can give the value.
    takes_events: ClassVar[bool] = True
    # What a filter of a counted field compares the value as, or empty for no filter.
    compared_as: ClassVar[str] = ""
    # Whether a template gives the value with its type, as it does for a ``many`` value and for
    # one with ``fields``. Each other value is the text of the template.
    is_typed_by_template: ClassVar[bool] = False
    # Whether the value can tell that nothing changed for its row, as ``is_unchanged`` says.
    tells_change: ClassVar[bool] = False
    # Whether the value is an id, which names nothing to a person.
    is_id: ClassVar[bool] = False
    # Whether the value is the id of an account at a service.
    holds_account: ClassVar[bool] = False
    # What a page shows for a row with no value.
    empty_text: ClassVar[str] = ""
    # How a page lays out the values of a list: ``chips``, ``lines`` or ``numbers``.
    list_layout: ClassVar[str] = "chips"
    # Whether the page of a row shows the value in a card of its own.
    has_card: ClassVar[bool] = False
    # The type of the value in a row that a script prints, for a type with no ``is_given``.
    printed_type: ClassVar[Any] = None
    # The Python type and the type of the column of a field, and of a ``many`` field.
    column_type: ClassVar[type] = str
    list_column: ClassVar[type[TypeDecorator]] = Many

    def __init__(self, entry: "spec.Entry", records: "dict[str, spec.Record] | None") -> None:
        self.entry = entry
        self.records = records

    def get_value_type(self, *, is_answer: bool = False):
        """The Python type of one value, with the limits of the entry. ``is_answer`` types the
        value as a step or an agent answers it."""
        max_length = self.entry.max_length or self.max_length
        return Annotated[str, pydantic.Field(max_length=max_length)]

    def get_column_arguments(self, table_prefix: str) -> list:
        """What the column takes after its name. ``table_prefix`` starts the name of each table
        of the app."""
        return []

    def make_column(self, table_prefix: str, *, is_unique: bool) -> tuple:
        """The annotation and the column of the field in the table of its record."""
        entry = self.entry
        if entry.many:
            return Mapped[list], mapped_column(
                entry.name, self.list_column, default=list, unique=is_unique
            )
        column_type = self.column_type
        return (
            Mapped[column_type] if entry.key else Mapped[column_type | None],
            mapped_column(
                entry.name,
                *self.get_column_arguments(table_prefix),
                default=None,
                unique=is_unique,
            ),
        )

    def select_value(self, column: ColumnElement) -> ColumnElement:
        """What a query of a row reads from ``column``, the column of the field."""
        return column

    def get_read_value(self, row: RowMapping, record: "spec.Record"):
        """What a template and the API read of the field in ``row``, a row of ``record`` that
        ``RecordRow.select_rows`` gave."""
        return row[self.entry.name]

    async def read_rows(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, value
    ) -> Any:
        """What a step reads in place of ``value``, which ``get_read_value`` gave for the row
        ``row_id`` of ``model``: the rows that the field names."""
        return value

    async def read_from(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, given: dict
    ) -> Any:
        """What the row ``row_id`` of ``model`` holds in the field. ``given`` holds the values
        that a start writes to that row before its first step."""
        table = model.__table__
        return await session.scalar(select(table.c[self.entry.name]).where(table.c.id == row_id))

    def get_row_value(self, value):
        """What a row holds for ``value``, a value as a start gives it."""
        return value

    def get_start_value(self, value):
        """What a start gives for ``value``, a value as a run holds it."""
        return value

    async def check_start_value(
        self, session: AsyncSession, app: "type[App] | None", value
    ) -> None:
        """Raise ``RowRefusedError`` when ``value``, which a start gives and which fits its
        Python type, names nothing that a run can use. ``app`` is None for a Workflow file."""

    def get_run_value(self, value):
        """What a run holds for ``value``, a field as a step reads it."""
        return value

    async def is_unchanged(self, value, version: str) -> bool:
        """Whether nothing changed for ``value`` since ``version``, which the last finished run
        on its row saved."""
        return False

    def get_covered_value(self, value):
        """What an approval keeps of ``value``, to find out later whether it changed."""
        return value

    def is_written(
        self, model: "type[RecordRow]", columns: dict, stored: RowMapping | None
    ) -> bool:
        """Whether a write of ``columns`` changes the field for a person who reads the row
        ``stored`` of ``model``, or a new row. A null clears a field of a stored row."""
        name = self.entry.name
        return name in columns and bool(stored or model.is_changed(columns[name], None))

    async def load_account_names(self) -> dict[str, str]:
        """The names of the accounts that a value can hold, by their ids."""
        return {}

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        """What the cells of ``column`` show from other tables, as ``FieldColumn.found``."""
        return {}

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        """The cell of one value, as ``ValueCells.get_value_cell`` says."""
        return ui.TextValue(str(value))

    def get_list_cell(self, texts: list[str]) -> ui.TextValue:
        """The cell of a list, from the words of each of its values."""
        entries = [text or "Not set" for text in texts]
        layout = self.list_layout
        if any(len(entry) > 40 for entry in entries):
            layout = "lines"
        return schemas.Entries(", ".join(entries), entries=entries, layout=layout)

    def get_held_text(self, value, column: "FieldColumn") -> str:
        """The words of ``value``, which a row holds in ``column``."""
        return column.get_text(value)

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        """The cell of ``row`` in ``column``, which loaded what the cells show."""
        return column.get_value_cell(row.read_value(self.entry.name), day)

    def get_group_day(self, row: "RecordRow", column: "FieldColumn") -> date | None:
        """The day that heads the group of ``row``, for a value with a day."""

    def get_group(self, row: "RecordRow", column: "FieldColumn") -> str | ui.TextValue:
        """What heads the group of ``row``. It is empty for a row with no value."""
        if self.entry.choices:
            return column.get_text(row.read_value(self.entry.name))
        return ""

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        """What the field of an edit starts with for ``row``, and the page that it links."""
        return pydantic_core.to_jsonable_python(row.read_value(self.entry.name)), None

    async def get_form_field(
        self, form: "FormFields", body_entry: "BodyEntry", shared: dict, link: ui.Link | None
    ) -> ui.Field:
        """The field of ``form`` for ``body_entry``, whose declaration is the entry. ``shared``
        holds what each field of a form takes, and ``link`` opens the row that the field
        starts with."""
        default = body_entry.default
        if self.entry.choices:
            options = form.list_choice_options(self.entry.choices)
            return form.get_choice_field(body_entry, shared, options)
        if self.entry.many:
            # Zero and False each take a line.
            # ast-grep-ignore: rule-2
            lines = [self.get_words(each) for each in default or [] if each is not None]
            return ui.TextAreaField(**shared, is_list=True, value="\n".join(lines))
        return await self.get_single_form_field(form, default, shared, link)

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        """The field of a form for one value with no ``choices``."""
        return ui.TextField(**shared, value=default or "")

    def get_input_options(self, form: "FormFields") -> dict:
        """What the shell needs to draw the field of a form, and only the type knows, as
        ``schemas.InputOptions`` names it."""
        return {"type": "choice" if self.entry.choices else self.name}

    def is_gone(self, value, found: dict | set[str]) -> bool:
        """Whether someone deleted what ``value`` names. ``found`` is what ``load_cells``
        gave."""
        return False

    def get_block(self, value) -> ui.Block:
        """The block that shows ``value`` in a question, and in a card on the page of a row."""
        return ui.Text(value)

    def get_asked_form(self) -> str:
        """How an ``ask`` step shows the value, as ``Entry.get_asked_form`` says."""
        return ""

    def get_words(self, value) -> str:
        """One value as a person reads it in the first message of a chat."""
        return str(value)

    def get_drawn_value(self, value):
        """What the drawing of an account reads for ``value``."""
        return value


class PlainType(FieldType):
    """A type with one plain value."""

    is_plain = True
    is_category = True
    can_be_approved = True
    compared_as = "text"


class TextType(PlainType):
    name = "text"
    max_length = 2_000
    is_prose = True
    can_title = True
    can_be_made_from_title = True

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return cells.get_text_cell(value)

    def get_asked_form(self) -> str:
        return "questions" if self.entry.many else "text"


class UntypedType(TextType):
    """The type of an entry that gives none: one with ``choices``, a text output with a
    ``value``, or one with ``fields``. No limit of its own applies to the text."""

    name = ""
    max_length = None
    is_prose = False
    can_title = False
    can_be_made_from_title = False

    def get_asked_form(self) -> str:
        # An entry with only ``choices`` holds text.
        return "" if self.entry.fields else super().get_asked_form()


class MarkdownType(PlainType):
    name = "markdown"
    max_length = 64_000
    is_document = True
    is_prose = True
    is_category = False
    has_card = True

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        return ui.TextAreaField(**shared, is_markdown=True, value=default or "")

    def get_block(self, value) -> ui.Block:
        return ui.Markdown(value)

    def get_asked_form(self) -> str:
        return "" if self.entry.many else self.name


class NumberType(PlainType):
    name = "number"
    holds_text = False
    has_range = True
    compared_as = "number"
    is_typed_by_template = True
    column_type = float
    list_layout = "numbers"

    def get_value_type(self, *, is_answer: bool = False):
        # A limit on the pair of types does not reach the schema that the agent reads.
        # Pydantic refuses a limit such as 1.5 on an int, so the int takes the whole
        # numbers inside the limits. A limit of 0 is a limit, so only None means none.
        minimum = self.entry.minimum
        # ast-grep-ignore: rule-2
        if minimum is not None:
            minimum = math.ceil(minimum)
        maximum = self.entry.maximum
        # ast-grep-ignore: rule-2
        if maximum is not None:
            maximum = math.floor(maximum)
        whole_limits = pydantic.Field(ge=minimum, le=maximum)
        # A column of numbers holds no Infinity and no NaN that Druks can read back.
        limits = pydantic.Field(ge=self.entry.minimum, le=self.entry.maximum, allow_inf_nan=False)
        return Annotated[int, whole_limits] | Annotated[float, limits]

    def get_column_arguments(self, table_prefix: str) -> list:
        return [Number]

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return ui.NumberValue(value)

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        return ui.NumberField(
            **shared, minimum=self.entry.minimum, maximum=self.entry.maximum, value=default
        )


class BooleanType(PlainType):
    name = "boolean"
    holds_text = False
    is_category = False
    compared_as = "boolean"
    is_typed_by_template = True
    column_type = bool
    list_layout = "numbers"

    def get_value_type(self, *, is_answer: bool = False):
        return bool

    def get_words(self, value) -> str:
        return "Yes" if value else "No"

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return ui.TextValue(self.get_words(value))

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        # A required box must be ticked, and the box sends false as a value too.
        return ui.CheckboxField(**{**shared, "is_required": False}, value=bool(default))


class TimeType(PlainType):
    name = "time"
    holds_text = False
    compared_as = ""
    is_typed_by_template = True
    column_type = datetime
    list_column = Times
    list_layout = "lines"

    def get_value_type(self, *, is_answer: bool = False):
        # A time with no offset is UTC, so it equals the time that a row holds.
        return Annotated[datetime, pydantic.AfterValidator(ensure_utc)]

    def get_covered_value(self, value):
        if not value:
            return value
        # The run and the row can give the same time with different offsets.
        times = [
            time and datetime.fromisoformat(str(time)).astimezone(UTC).isoformat()
            for time in self.entry.list_items(value)
        ]
        return times if self.entry.many else times[0]

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        time = ui.TimeValue(value)
        if day:
            return ui.TextValue(format_time(time.when, cells.clock.zone, day))
        return time

    def get_group_day(self, row: "RecordRow", column: "FieldColumn") -> date | None:
        if when := row.read_value(self.entry.name):
            return column.clock.get_day(when)

    def get_group(self, row: "RecordRow", column: "FieldColumn") -> str | ui.TextValue:
        day = self.get_group_day(row, column)
        return column.clock.get_day_line(day) if day else ""

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        # The file gives a time as text, and the body reads one with no offset as UTC.
        time = pydantic.TypeAdapter(self.get_value_type() | None).validate_python(default)
        return ui.DateTimeField(**shared, value=time)


class SlugType(PlainType):
    name = "slug"
    can_title = True
    can_be_made_from_title = True


class RepositoryType(PlainType):
    name = "repository"
    max_length = 140
    can_title = True
    tells_change = True

    def get_value_type(self, *, is_answer: bool = False):
        return Annotated[
            super().get_value_type(is_answer=is_answer),
            named(
                constants.REPOSITORY,
                "is no repository. Give it as 'owner/name', such as 'acme/site'.",
            ),
        ]

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        return ui.TextField(**shared, placeholder="owner/name", value=default or "")

    async def is_unchanged(self, value, version: str) -> bool:
        # A repository changed when its head is another commit.
        # The card of a service uses the records of the catalog, which hold these types.
        from druks.services.github import Github  # noqa: PLC0415

        return await Github.is_head(value, version)


class AgentType(PlainType):
    name = "agent"

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        # The module of the agents imports the manifest files.
        from druks.agents.models import Agent  # noqa: PLC0415

        return {agent.slug: agent.name for agent in await Agent.list_public(session)}

    def get_held_text(self, value, column: "FieldColumn") -> str:
        return column.found.get(value, "Agent removed")

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        slugs = self.entry.list_items(row.read_value(self.entry.name)) or []
        names = [self.get_held_text(slug, column) for slug in slugs if slug]
        return ui.TextValue(", ".join(names))

    async def get_form_field(
        self, form: "FormFields", body_entry: "BodyEntry", shared: dict, link: ui.Link | None
    ) -> ui.Field:
        options = await form.list_agent_options(self.entry.choices)
        return form.get_choice_field(body_entry, shared, options)

    def get_input_options(self, form: "FormFields") -> dict:
        return {"type": self.name}


class UserType(FieldType):
    """A user of Druks. The column holds the id of the account, as each table of Druks does,
    and each other place gives the username."""

    name = "user"
    single = "one user of Druks"
    holds_text = False
    is_category = True
    is_person = True
    takes_events = False

    def get_column_arguments(self, table_prefix: str) -> list:
        return [ForeignKey("accounts.id", ondelete="RESTRICT")]

    @staticmethod
    async def get_user(
        session: AsyncSession, app: "type[App] | None", name: str, username: str
    ) -> Account:
        """The account of the user ``username``, which the ``user`` value ``name`` gives.
        Raises ``RowRefusedError`` for a username of no account that signs in, and for a user
        who cannot use ``app``."""
        account = await Account.get_for_username(session, username)
        if not account or account.kind != AccountKind.OPERATOR:
            raise RowRefusedError(
                f"'{name}' gives the username '{username}', and no user of Druks has it. Give "
                "the username of a user who can use the app."
            )
        if app and not await account.can_use_app(app):
            raise RowRefusedError(
                f"'{name}' gives the user '{account.username}', who cannot use the app "
                f"'{app.name}'. Ask an admin to add the account to a team that lists the app, "
                "or give another user."
            )
        return account

    async def check_start_value(
        self, session: AsyncSession, app: "type[App] | None", value
    ) -> None:
        await self.get_user(session, app, self.entry.name, value)

    def select_value(self, column: ColumnElement) -> ColumnElement:
        username = select(Account.username).where(Account.id == column).scalar_subquery()
        return username.label(column.name)

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        users = [row.read_value(self.entry.name) for row in rows]
        usernames = await session.execute(
            select(Account.id, Account.username).where(Account.id.in_(users))
        )
        return dict(usernames.all())

    def get_held_text(self, value, column: "FieldColumn") -> str:
        return column.found.get(value, "Account removed").partition("@")[0]

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        user = row.read_value(self.entry.name)
        return ui.TextValue(self.get_held_text(user, column) if user else "")

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        return column.found.get(row.read_value(self.entry.name), ""), None

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        options = await form.list_user_options()
        return ui.SelectField(**shared, options=options, value=default or "")


class GuestType(FieldType):
    """The guest that a row belongs to, whom Druks writes."""

    name = "guest"
    single = "one guest"
    is_person = True
    is_given = False

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        if value.startswith("+"):
            return ui.TextValue(value)
        return ui.TextValue("A guest without a phone number")


class FileType(FieldType):
    """A file that Druks stores. A start, a body and an approval hold the id of the file, and
    a run and the API hold what the file is, as ``StoredFile``."""

    name = "file"
    single = "one file"
    holds_text = False
    can_be_approved = True
    takes_events = False
    is_id = True
    has_card = True

    def get_value_type(self, *, is_answer: bool = False):
        """An answer gives the path of a new file in the box, the value of a stored file that
        the step read, or null, which empties the field."""
        if not is_answer:
            return super().get_value_type()
        return (
            Annotated[
                File,
                pydantic.PlainSerializer(lambda file: StoredFile.model_validate(file).model_dump()),
            ]
            | StoredFile
            | None
        )

    def make_column(self, table_prefix: str, *, is_unique: bool) -> tuple:
        # The check refuses a file as a key, so a file column is never unique.
        return Mapped[File | None], FileField(self.entry.name)

    @staticmethod
    async def get_file(session: AsyncSession, app: "type[App]", name: str, file_id: str) -> File:
        """The file ``file_id``, which the ``file`` value ``name`` gives. Raises
        ``RowRefusedError`` for a file of another app and for a file that someone deleted, so a
        value names only a file that a person of ``app`` can open."""
        stored = await session.get(FileRecord, file_id)
        if not stored or stored.deleted_at or stored.app != app.name:
            raise RowRefusedError(
                f"'{name}' gives the file '{file_id}', and the app '{app.name}' has no such file. "
                "Give a file that a person uploaded to the app, or that a step of the app saved."
            )
        return File(
            id=stored.id, name=stored.name, size=stored.size, content_type=stored.content_type
        )

    async def check_start_value(
        self, session: AsyncSession, app: "type[App] | None", value
    ) -> None:
        await self.get_file(session, app, self.entry.name, value)

    def get_read_value(self, row: RowMapping, record: "spec.Record"):
        file = row[self.entry.name]
        return StoredFile.model_validate(file).model_dump() if file else file

    def get_row_value(self, value):
        return File(id=value) if value else value

    def get_start_value(self, value):
        # The value of another workflow can have another type, which the start refuses.
        return value["id"] if value and type(value) is dict else value

    def get_covered_value(self, value):
        # Only the id identifies a file.
        return StoredFile.model_validate(value).id if value else value

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        file_ids = [file.id for row in rows if (file := row.read_value(self.entry.name))]
        return await FileRecord.list_deleted_ids(session, file_ids)

    def is_gone(self, value, found: dict | set[str]) -> bool:
        return bool(value) and value.id in found

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        file = row.read_value(self.entry.name)
        if not file:
            return ui.TextValue("")
        if self.is_gone(file, column.found):
            return ui.TextValue(constants.FILE_GONE)
        return ui.TextValue(file.name, link=ui.Link(url=file.url))

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        file = row.read_value(self.entry.name)
        return None if self.is_gone(file, column.found) else file, None

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        return ui.UploadField(**shared, value=default)

    def get_block(self, value) -> ui.Block:
        """An image, an MP4 video, or else a link that opens the file. The address is the route
        of the file, so only a person who can use its app opens it."""
        file = self.get_drawn_value(value)
        if file.content_type.startswith("image/") and file.content_type in INLINE_CONTENT_TYPES:
            return ui.Image(url=file.url, alternative_text=file.name)
        if file.content_type == "video/mp4":
            return ui.Video(url=file.url, title=file.name)
        return ui.Link(file.name, url=file.url)

    def get_asked_form(self) -> str:
        return self.name

    def get_drawn_value(self, value):
        return ui.FileSummary.model_validate(value)


class ApprovalType(FieldType):
    """The person who approved the fields that the field ``covers``, and the time. It counts
    only while the row holds the values that the person saw."""

    name = "approval"
    single = "one approval"
    holds_text = False
    is_given = False
    takes_events = False
    # A script can give back an approval as the step read it or empty it with null. Only the
    # write can compare it with the approval that the step read.
    printed_type = pydantic.JsonValue
    column_type = dict
    empty_text = "Not yet"

    def get_value_type(self, *, is_answer: bool = False):
        return type(None)

    def get_read_value(self, row: RowMapping, record: "spec.Record"):
        return record.get_approval(self.entry, row)

    async def read_from(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, given: dict
    ) -> Any:
        query = model.select_rows(model.__table__).where(model.__table__.c.id == row_id)
        current = dict((await session.execute(query)).mappings().one())
        for covered in model.record.fields:
            if covered.name in self.entry.covers and covered.name in given:
                covered_type = covered.get_type(self.records)
                current[covered.name] = covered_type.get_row_value(given[covered.name])
        return model.record.get_approval(self.entry, current)

    def is_written(
        self, model: "type[RecordRow]", columns: dict, stored: RowMapping | None
    ) -> bool:
        """An approval changes when the value that a reader sees changes."""
        if not stored:
            return super().is_written(model, columns, stored)
        if self.entry.name not in columns and columns.keys().isdisjoint(self.entry.covers):
            return False
        before = model.record.get_approval(self.entry, stored)
        return before != model.record.get_approval(self.entry, {**stored, **columns})

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        when = datetime.fromisoformat(value["at"])
        approved_at = format_time(when, cells.clock.zone, day, inline=True)
        return ui.TextValue(f"{value['by'].partition('@')[0]}, {approved_at}")

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        names = [self.entry.name, *self.entry.covers]
        covered = {name: row.read_value(name) for name in names}
        return column.get_value_cell(row.record.get_approval(self.entry, covered), day)


class RecordType(FieldType):
    """A type that is the name of a record."""

    @property
    def record(self) -> "spec.Record":
        """The record that the type names. ``get_type`` must have got the records."""
        if not self.records:
            raise LookupError(
                f"'{self.entry.name}' names the record '{self.entry.type}'. Give 'get_type' the "
                "records of the App file."
            )
        return self.records[self.entry.type]


class LinkType(RecordType):
    """One row of the record that the type names. The column holds the id of the row. A
    person, a step and a run give the key of the row."""

    is_category = True
    column_type = int

    def get_column_arguments(self, table_prefix: str) -> list:
        table = f"{table_prefix}{snake_name(self.record.name)}"
        return [ForeignKey(f"{table}.id", ondelete="SET NULL")]

    async def read_rows(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, value
    ) -> Any:
        """The fields of the linked row."""
        if not value:
            return value
        linked = model.get_model(self.record.name)
        table = linked.__table__
        found = await session.execute(linked.select_rows(table).where(table.c.id == value))
        [fields] = linked.list_row_fields([found.mappings().one()])
        return fields

    def get_run_value(self, value):
        return value[self.record.key_field.name] if value else None

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        return await column.load_linked_rows(session, rows, account)

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        return ui.TextValue(
            self.get_held_text(row.read_value(self.entry.name), column),
            link=column.get_linked_page(row),
        )

    def get_held_text(self, value, column: "FieldColumn") -> str:
        """The title of the linked row. It is empty for a row that the account does not see."""
        linked = column.found.get(value)
        return linked.get_title(column.clock.zone) if linked else ""

    def get_group(self, row: "RecordRow", column: "FieldColumn") -> str | ui.TextValue:
        cell = self.get_row_cell(row, column, None)
        # Only a row with a page gives a link.
        return cell if cell.link else cell.text

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        linked = column.get_linked_row(row)
        if not linked:
            return "", None
        key = linked.read_value(linked.record.key_field.name)
        return str(key), column.get_linked_page(row)

    async def get_single_form_field(
        self, form: "FormFields", default, shared: dict, link: ui.Link | None
    ) -> ui.Field:
        options = await form.list_row_options(self.record, default, link)
        return ui.SelectField(**shared, options=options, value=default or "")

    def get_input_options(self, form: "FormFields") -> dict:
        return {
            "empty": f"No {self.record.get_label_plural()} yet.",
            "add": form.find_add_link(self.record),
        }


class RowsType(RecordType):
    """The rows of the record that the type names, which a ``many`` entry lists. Such a field
    of a record is no column, because a listed row names the row that lists it."""

    async def read_rows(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, value
    ) -> Any:
        """The fields of each listed row."""
        listed = model.get_model(self.record.name)
        table = listed.__table__
        owner_link = table.c[model.record.link_column]
        query = listed.select_rows(table).where(owner_link == row_id).order_by(table.c.id)
        rows = await session.execute(query)
        return listed.list_row_fields(rows.mappings())

    async def read_from(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, given: dict
    ) -> Any:
        """The ids of the listed rows."""
        listed = model.get_model(self.record.name).__table__
        owner_link = listed.c[model.record.link_column]
        return (await session.scalars(select(listed.c.id).where(owner_link == row_id))).all()

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        return await column.load_listed_rows(session, rows, account)

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        return column.found[row.id]

    def get_input_options(self, form: "FormFields") -> dict:
        return {"row_label": self.record.get_label()}


class SignInType(FieldType):
    """One sign-in of a person to the service that the type names. The column holds the id of
    the sign-in, and a person names it by its login."""

    is_id = True

    @property
    def service(self) -> "type[Service]":
        return self.entry.find_sign_in_service()

    def get_column_arguments(self, table_prefix: str) -> list:
        # A row with a sign-in goes when its sign-in goes.
        return [ForeignKey("vault.id", ondelete="CASCADE")]

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        return row.key, None

    async def get_form_field(
        self, form: "FormFields", body_entry: "BodyEntry", shared: dict, link: ui.Link | None
    ) -> ui.Field:
        options = await form.list_sign_in_options(self.service)
        return form.get_choice_field(body_entry, shared, options)

    def get_input_options(self, form: "FormFields") -> dict:
        return {
            "type": "account",
            "service": self.service.title,
            "connect": form.get_connect_url(self.service),
        }


class AccountType(PlainType):
    """An account at the service that the type names, which the install of the service grants
    Druks. The value is the id of the account, and a page and a question show its name."""

    is_id = True
    holds_account = True

    @property
    def service(self) -> "type[Service]":
        return self.entry.find_account_service()

    async def load_account_names(self) -> dict[str, str]:
        return await self.service.list_granted_accounts()

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return ui.TextValue(cells.account_names.get(value) or "Account removed")

    def get_list_cell(self, texts: list[str]) -> ui.TextValue:
        return ui.TextValue(", ".join(text for text in texts if text))

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        if not column.account_names:
            return ui.TextValue("Not connected")
        return super().get_row_cell(row, column, day)

    async def get_form_field(
        self, form: "FormFields", body_entry: "BodyEntry", shared: dict, link: ui.Link | None
    ) -> ui.Field:
        options = form.list_account_options(await self.load_account_names())
        return form.get_choice_field(body_entry, shared, options)

    def get_input_options(self, form: "FormFields") -> dict:
        return {
            "type": "account",
            "service": self.service.title,
            "install": True,
            "connect": form.get_install_url(),
        }


# Each type that a file names with a word of its own, in the order of the refusals.
TYPES: dict[str, type[FieldType]] = {
    type_class.name: type_class
    for type_class in (
        TextType,
        MarkdownType,
        NumberType,
        BooleanType,
        TimeType,
        SlugType,
        RepositoryType,
        AgentType,
        UserType,
        GuestType,
        FileType,
        ApprovalType,
    )
}
