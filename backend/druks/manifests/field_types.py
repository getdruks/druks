"""All that Druks does in its own way with a value of one type is on the class of that type."""

import math
from collections import Counter
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Annotated, Any, ClassVar

import pydantic
import pydantic_core
from githubkit.exception import RequestError, RequestFailed
from sqlalchemy import ColumnElement, ForeignKey, func, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column
from sqlalchemy.types import TypeDecorator

from druks import models, ui
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.core.utils.time import ensure_utc, format_time
from druks.files import File, FileField
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.registry import ChosenByKey

from . import constants, schemas
from .contracts import StoredFile, named
from .exceptions import RowRefusedError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from druks.apps import App
    from druks.services import Service

    from . import spec
    from .cells import FieldColumn, ValueCells
    from .datastructures import BodyEntry
    from .forms import FormFields
    from .models import RecordRow


def sort_options(options: "Iterable[ui.Option]") -> list[ui.Option]:
    return sorted(options, key=lambda option: option.label.casefold())


async def check_granted_accounts(declarations: "Iterable[spec.Entry]", values: dict) -> dict:
    """``values`` with the ID of each account in place of its name. Raises ``RowRefusedError``
    as ``AccountType.get_account_ids`` does."""
    checked = dict(values)
    for declaration in declarations:
        field_type = declaration.get_type()
        given = values.get(declaration.name)
        # Null empties the field, and an empty text gives no account.
        # ast-grep-ignore: rule-2
        if field_type.holds_account and given is not None:
            checked[declaration.name] = await field_type.get_account_ids(given)
    return checked


class FieldType(ChosenByKey):
    """What Druks does with a value of ``entry``, a field, an input or an output. This class
    treats the value as a text, and each subclass overrides only what differs.

    ``Entry.get_type`` gives the type. Do not store it on a part of a file: the type can be the
    slug of a service, and the services change while Druks runs."""

    # The name that a file gives the type. A record or a service names the other types.
    name: ClassVar[str] = ""
    # What a value holds, in words, for a type that refuses ``many``.
    single: ClassVar[str] = ""
    # Whether ``choices`` and ``maxLength`` can limit the value. A choice is a text, so a
    # value that is no text is never one of the choices.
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
    # Whether the value is words that a person can write over.
    is_prose: ClassVar[bool] = False
    # Whether the value can stand under a point of a chart.
    is_category: ClassVar[bool] = False
    # Whether the value has a place on an axis, before and after other values.
    is_ordered: ClassVar[bool] = False
    # Whether the value can be a code, a few letters before a number, such as "W12".
    can_be_code: ClassVar[bool] = False
    can_title: ClassVar[bool] = False
    # Why the value cannot be the key of a row, or empty when it can.
    no_key_reason: ClassVar[str] = ""
    # Whether the type fits a key that Druks makes from a title.
    can_be_made_from_title: ClassVar[bool] = False
    # Whether the ``of`` of an approval can name the field. An approval covers values that a
    # person saw: a plain value or a file, no person and no other approval.
    can_be_approved: ClassVar[bool] = False
    is_person: ClassVar[bool] = False
    # Whether a person, a step or an agent gives the value. Druks fills each other type
    # itself, so only a field of a record has such a type.
    is_given: ClassVar[bool] = True
    takes_events: ClassVar[bool] = True
    # Whether a value of an event that only has the same name fills the value.
    is_filled_by_name: ClassVar[bool] = True
    # What a filter of a counted field compares the value as, or empty for no filter.
    compared_as: ClassVar[str] = ""
    # Whether a template gives the value with its type, as it does for a ``many`` value and for
    # one with ``fields``. Each other value is the text of the template.
    is_typed_by_template: ClassVar[bool] = False
    # Whether ``is_unchanged`` can answer. ``skipUnchanged`` needs a field of such a type.
    tells_change: ClassVar[bool] = False
    # Whether the value is an id, which names nothing to a person.
    is_id: ClassVar[bool] = False
    # Whether the value is the id of an account at a service. Such a type has
    # ``get_account_ids``, which gives the id for a name.
    holds_account: ClassVar[bool] = False
    # What a page shows for a row with no value.
    empty_text: ClassVar[str] = ""
    # How a page lays out the values of a list: ``chips``, ``lines`` or ``numbers``.
    list_layout: ClassVar[str] = "chips"
    # The type of the value in a row that a script prints, for a type with no ``is_given``.
    printed_type: ClassVar[Any] = None
    # The Python type and the type of the column of a field, and of a ``many`` field.
    column_type: ClassVar[type] = str
    list_column: ClassVar[type[TypeDecorator]] = models.Many

    def __init_subclass__(cls, *, key: str = "", **kwargs) -> None:
        super().__init_subclass__(key=key, **kwargs)
        cls.name = key

    def __init__(self, entry: "spec.Entry", records: "dict[str, spec.Record] | None") -> None:
        self.entry = entry
        self.records = records

    def get_value_type(self, *, is_answer: bool = False):
        """``is_answer`` types the value as a step or an agent answers it."""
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

    async def check_given(self, session: AsyncSession, value):
        """What Druks keeps of ``value``, which a person gives and which is not empty. Raises
        ``RowRefusedError`` for a value that the person cannot give."""
        return value

    async def check_value(self, session: AsyncSession, value) -> None:
        """Raise ``RowRefusedError`` when a field cannot hold ``value``, whoever writes it."""

    async def get_column_value(self, session: AsyncSession, app: "type[App] | None", value):
        """What the column of a field takes for ``value``, a value as a person or a step gives
        it. Raises ``RowRefusedError`` for a value that names nothing that ``app`` can use.
        ``app`` is None for an input of a Workflow file."""
        return value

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
        """Whether a write of ``columns`` changes the field for a person who reads the row.
        ``stored`` is None for a new row."""
        name = self.entry.name
        # For a stored row, ``columns`` holds only the values that differ, so a null there is
        # a change too.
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
        """What the cells of ``column`` show from other tables. ``column.found`` keeps it."""
        return {}

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return ui.TextValue(str(value))

    def get_list_cell(self, texts: list[str]) -> ui.TextValue:
        entries = [text or "Not set" for text in texts]
        layout = self.list_layout
        if any(len(entry) > 40 for entry in entries):
            layout = "lines"
        return schemas.Entries(", ".join(entries), entries=entries, layout=layout)

    def get_held_text(self, value, column: "FieldColumn") -> str:
        """The words of ``value`` as a row holds it."""
        return column.get_text(value)

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        """``column`` must have loaded ``row``."""
        return column.get_value_cell(row.read_value(self.entry.name), day)

    def get_group_day(self, row: "RecordRow", column: "FieldColumn") -> date | None:
        """The day that heads the group of ``row``, for a value with a day."""

    def get_group(self, row: "RecordRow", column: "FieldColumn") -> str | ui.TextValue:
        """What heads the group of ``row``. It is empty for a row with no value, and for a
        linked row that the account does not see."""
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
        """``body_entry.declaration`` is ``self.entry``. ``shared`` holds what each field of a
        form takes, and ``link`` opens the row that the field starts with."""
        default = body_entry.default
        options = await self.list_options(form, default, link)
        # A select with no option yet is still a select.
        # ast-grep-ignore: rule-2
        if options is not None:
            return form.get_choice_field(body_entry, shared, options)
        if self.entry.many:
            # Zero and False each take a line.
            # ast-grep-ignore: rule-2
            lines = [self.get_words(each) for each in default or [] if each is not None]
            return ui.TextAreaField(**shared, is_list=True, value="\n".join(lines))
        return self.get_single_form_field(default, shared)

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        """What a person chooses the value from in ``form``, or None when the person writes it.
        ``link`` opens the row that ``default`` names."""
        if self.entry.choices:
            return form.list_choice_options(self.entry.choices)

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        return ui.TextField(**shared, value=default or "")

    def get_input_options(self, form: "FormFields") -> dict:
        """The keys of ``schemas.InputOptions`` that only the type knows."""
        return {"type": "choice" if self.entry.choices else self.name}

    def is_gone(self, value, found: dict | set[str]) -> bool:
        """Whether someone deleted what ``value`` names. ``found`` is what ``load_cells``
        gave."""
        return False

    def get_block(self, value) -> ui.Block:
        """The block that shows ``value`` in a question, and in a card on the page of a row."""
        return ui.Text(value)

    def get_asked_form(self) -> str:
        """How an ``ask`` step shows the value. It is empty for a type that an ``ask`` step
        cannot show without an approval."""
        return ""

    def get_words(self, value) -> str:
        return str(value)

    def get_drawn_value(self, value):
        """What the drawing of an account reads for ``value``."""
        return value


class PlainType(FieldType):
    is_plain = True
    is_category = True
    can_be_approved = True
    compared_as = "text"


class TextType(PlainType, key="text"):
    max_length = 2_000
    is_prose = True
    can_be_code = True
    can_title = True
    can_be_made_from_title = True

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return cells.get_text_cell(value)

    def get_asked_form(self) -> str:
        return "questions" if self.entry.many else "text"


class UntypedType(TextType):
    max_length = None
    is_prose = False
    can_title = False
    can_be_made_from_title = False

    def get_asked_form(self) -> str:
        # An entry with only ``choices`` holds text.
        return "" if self.entry.fields else super().get_asked_form()


class MarkdownType(PlainType, key="markdown"):
    max_length = 64_000
    is_document = True
    is_prose = True
    is_category = False

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        return ui.TextAreaField(**shared, is_markdown=True, value=default or "")

    def get_block(self, value) -> ui.Block:
        return ui.Markdown(value)

    def get_asked_form(self) -> str:
        return "" if self.entry.many else self.name


class NumberType(PlainType, key="number"):
    holds_text = False
    has_range = True
    is_ordered = True
    compared_as = "number"
    is_typed_by_template = True
    column_type = float
    list_layout = "numbers"

    def get_value_type(self, *, is_answer: bool = False):
        # A limit on the pair of types does not reach the schema that the agent reads.
        # Pydantic refuses a limit such as 1.5 on an int, so the int takes the whole
        # numbers inside the limits. A limit of 0 is a limit, so only None means none.
        minimum, maximum = self.entry.minimum, self.entry.maximum
        int_limits = pydantic.Field(
            # ast-grep-ignore: rule-2
            ge=None if minimum is None else math.ceil(minimum),
            # ast-grep-ignore: rule-2
            le=None if maximum is None else math.floor(maximum),
        )
        # A column of numbers holds no Infinity and no NaN that Druks can read back.
        float_limits = pydantic.Field(ge=minimum, le=maximum, allow_inf_nan=False)
        return Annotated[int, int_limits] | Annotated[float, float_limits]

    def get_column_arguments(self, table_prefix: str) -> list:
        return [models.Number]

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        return ui.NumberValue(value)

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        return ui.NumberField(
            **shared, minimum=self.entry.minimum, maximum=self.entry.maximum, value=default
        )


class BooleanType(PlainType, key="boolean"):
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

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        # A required box must be ticked, and the box sends false as a value too.
        return ui.CheckboxField(**{**shared, "is_required": False}, value=bool(default))


class TimeType(PlainType, key="time"):
    holds_text = False
    is_ordered = True
    compared_as = ""
    is_typed_by_template = True
    column_type = datetime
    list_column = models.Times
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

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        # The file gives a time as text, and the body reads one with no offset as UTC.
        time = pydantic.TypeAdapter(self.get_value_type() | None).validate_python(default)
        return ui.DateTimeField(**shared, value=time)


class SlugType(PlainType, key="slug"):
    can_be_code = True
    can_title = True
    can_be_made_from_title = True


class RepositoryType(PlainType, key="repository"):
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

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        return ui.TextField(**shared, placeholder="owner/name", value=default or "")

    async def check_given(self, session: AsyncSession, value):
        """Raises ``RowRefusedError`` for a repository that GitHub does not find, and
        ``GitHubUnavailableError`` for each other failure."""
        # The card of a service uses the records of the catalog, which hold these types.
        from druks.services.github import Github  # noqa: PLC0415
        from druks.services.github.exceptions import (  # noqa: PLC0415
            GitHubUnavailableError,
            RepositoryNotFoundError,
        )

        full_names = []
        for repo in self.entry.list_items(value):
            try:
                # GitHub answers the name in its own case, and the new name of a renamed
                # repository. A row keeps that name, which the events of GitHub carry.
                full_names.append((await Github.get_repository(repo))["full_name"])
            except RepositoryNotFoundError as error:
                raise RowRefusedError(str(error)) from error
            except RequestFailed as error:
                raise GitHubUnavailableError(
                    f"GitHub answered the read of the repository '{repo}' with the status "
                    f"{error.response.status_code}. Try again later."
                ) from error
            except RequestError as error:
                raise GitHubUnavailableError(
                    f"GitHub did not answer the read of the repository '{repo}'. Try again later."
                ) from error
        return full_names if self.entry.many else full_names[0]

    async def is_unchanged(self, value, version: str) -> bool:
        # As in ``check_given``.
        from druks.services.github import Github  # noqa: PLC0415

        # A repository changed when its head is another commit.
        return await Github.is_head(value, version)


class AgentType(PlainType, key="agent"):
    # The name of a value says nothing about an agent, so only a template gives one.
    is_filled_by_name = False

    @staticmethod
    async def get_agent_names(session: AsyncSession) -> dict[str, str]:
        """The name of each public agent by its slug."""
        # The module of the agents imports the manifest files, which hold these types.
        from druks.agents.models import Agent  # noqa: PLC0415

        return {agent.slug: agent.name for agent in await Agent.list_public(session)}

    async def check_value(self, session: AsyncSession, value) -> None:
        names = await self.get_agent_names(session)
        for slug in self.entry.list_items(value):
            # A ``forEach`` step gives null for a call that left the output out.
            # ast-grep-ignore: rule-2
            if slug is not None and slug not in names:
                raise RowRefusedError(
                    f"'{self.entry.name}' names '{slug}', which is not the slug of a public agent. "
                    "Choose a public agent."
                )

    async def load_cells(
        self,
        column: "FieldColumn",
        session: AsyncSession,
        rows: "Sequence[RecordRow]",
        account: Account | None,
    ) -> dict | set[str]:
        return await self.get_agent_names(session)

    def get_held_text(self, value, column: "FieldColumn") -> str:
        return column.found.get(value, "Agent removed")

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        slugs = self.entry.list_items(row.read_value(self.entry.name)) or []
        names = [self.get_held_text(slug, column) for slug in slugs if slug]
        return ui.TextValue(", ".join(names))

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        names = await self.get_agent_names(form.session)
        slugs = self.entry.choices or names
        return sort_options(
            ui.Option(name, value=slug) for slug, name in names.items() if slug in slugs
        )

    def get_input_options(self, form: "FormFields") -> dict:
        return {"type": self.name}


class UserType(FieldType, key="user"):
    """The column holds the id of the account, and each other place gives the username."""

    single = "one user of Druks"
    holds_text = False
    is_category = True
    no_key_reason = "A row belongs to each person who can use the app, and no user names it."
    is_person = True
    takes_events = False

    def get_column_arguments(self, table_prefix: str) -> list:
        return [ForeignKey("accounts.id", ondelete="RESTRICT")]

    @staticmethod
    async def get_user(
        session: AsyncSession, app: "type[App] | None", name: str, username: str
    ) -> Account:
        """Raises ``RowRefusedError`` for a username of no account that signs in, and for a
        user who cannot use ``app``."""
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

    async def get_column_value(self, session: AsyncSession, app: "type[App] | None", value):
        if value:
            return (await self.get_user(session, app, self.entry.name, value)).id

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

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        accounts = await Account.list_operators(form.session)
        return sort_options(
            [
                ui.Option(account.username, value=account.username)
                for account in accounts
                # Each account that signs in can use a Workflow file, which has no app.
                if not form.app or await account.can_use_app(form.app)
            ]
        )


class GuestType(FieldType, key="guest"):
    single = "one guest"
    is_person = True
    is_given = False

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        if value.startswith("+"):
            return ui.TextValue(value)
        # The value of a guest with no phone number is an id, which names nothing to a person.
        return ui.TextValue("A guest without a phone number")


class FileType(FieldType, key="file"):
    """A file that Druks stores. A start, a body and an approval hold the id of the file, and
    a run and the API hold what the file is, as ``StoredFile``."""

    single = "one file"
    holds_text = False
    no_key_reason = "A key names the row in a text, and a file is no text."
    can_be_approved = True
    takes_events = False
    is_id = True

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
        """Raises ``RowRefusedError`` for a file of another app and for a file that someone
        deleted, so a value names only a file that a person of ``app`` can open."""
        stored = await session.get(FileRecord, file_id)
        if not stored or stored.deleted_at or stored.app != app.name:
            raise RowRefusedError(
                f"'{name}' gives the file '{file_id}', and the app '{app.name}' has no such file. "
                "Give a file that a person uploaded to the app, or that a step of the app saved."
            )
        return File(
            id=stored.id, name=stored.name, size=stored.size, content_type=stored.content_type
        )

    async def get_column_value(self, session: AsyncSession, app: "type[App] | None", value):
        # An answer that gives a file with an empty id is refused, not read as no file.
        if value:
            # A form gives the id of a file, and a step gives the file as it reads it.
            file_id = self.get_start_value(value)
            return await self.get_file(session, app, self.entry.name, file_id)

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

    def get_single_form_field(self, default, shared: dict) -> ui.Field:
        return ui.UploadField(**shared, value=default)

    def get_block(self, value) -> ui.Block:
        # The address of the file is its route, so only a person who can use its app opens it.
        file = self.get_drawn_value(value)
        # The route serves only these types inline. Another image, such as an SVG, downloads.
        if file.content_type.startswith("image/") and file.content_type in INLINE_CONTENT_TYPES:
            return ui.Image(url=file.url, alternative_text=file.name)
        if file.content_type == "video/mp4":
            return ui.Video(url=file.url, title=file.name)
        return ui.Link(file.name, url=file.url)

    def get_asked_form(self) -> str:
        return self.name

    def get_drawn_value(self, value):
        return ui.FileSummary.model_validate(value)


class ApprovalType(FieldType, key="approval"):
    """The person who approved the fields that the field ``covers``, and the time. It counts
    only while the row holds the values that the person saw."""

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
        for field in model.record.fields:
            if field.name in self.entry.covers and field.name in given:
                field_type = field.get_type(self.records)
                current[field.name] = field_type.get_row_value(given[field.name])
        return model.record.get_approval(self.entry, current)

    def is_written(
        self, model: "type[RecordRow]", columns: dict, stored: RowMapping | None
    ) -> bool:
        if not stored:
            return super().is_written(model, columns, stored)
        # A write of a covered field can end the approval that a reader sees.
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
        values = {name: row.read_value(name) for name in names}
        return column.get_value_cell(row.record.get_approval(self.entry, values), day)


class RecordType(FieldType):
    @property
    def record(self) -> "spec.Record":
        """``get_type`` must have got the records."""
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
        table = f"{table_prefix}{models.snake_name(self.record.name)}"
        return [ForeignKey(f"{table}.id", ondelete="SET NULL")]

    async def read_rows(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, value
    ) -> Any:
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
        """The rows that the field of ``rows`` links and that the account sees, by their ids."""
        linked = column.model.get_model(self.record.name)
        visible = linked.select_visible_rows(account)
        linked_ids = [row_id for row in rows if (row_id := row.read_value(self.entry.name))]
        linked_rows = await session.scalars(
            select(aliased(linked, visible)).where(visible.c.id.in_(linked_ids))
        )
        return {row.id: row for row in linked_rows}

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        return ui.TextValue(
            self.get_held_text(row.read_value(self.entry.name), column),
            link=column.get_linked_page(row),
        )

    def get_held_text(self, value, column: "FieldColumn") -> str:
        """It is empty for a linked row that the account does not see."""
        linked = column.found.get(value)
        return linked.get_title(column.clock.zone) if linked else ""

    def get_group(self, row: "RecordRow", column: "FieldColumn") -> str | ui.TextValue:
        cell = self.get_row_cell(row, column, None)
        # A head with nothing to open is plain text.
        return cell if cell.link else cell.text

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        linked = column.get_linked_row(row)
        if not linked:
            return "", None
        key = linked.read_value(linked.record.key_field.name)
        return str(key), column.get_linked_page(row)

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        return await super().list_options(form, default, link) or await form.list_row_options(
            self.record, default, link
        )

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
        listed = model.get_model(self.record.name)
        table = listed.__table__
        owner_link = table.c[model.record.link_column]
        query = listed.select_rows(table).where(owner_link == row_id).order_by(table.c.id)
        rows = await session.execute(query)
        return listed.list_row_fields(rows.mappings())

    async def read_from(
        self, session: AsyncSession, model: "type[RecordRow]", row_id: int, given: dict
    ) -> Any:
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
        """The cell of each of ``rows``, by its id: the number of the rows that it lists, or a
        chip for each of them."""
        ids = [row.id for row in rows]
        listed = column.model.get_model(self.record.name)
        visible = listed.select_visible_rows(account)
        owner_id = visible.c[column.model.record.link_column]
        if not column.has_chips:
            statement = select(owner_id, func.count()).where(owner_id.in_(ids)).group_by(owner_id)
            counts = dict((await session.execute(statement)).all())
            return {row_id: ui.NumberValue(counts.get(row_id, 0)) for row_id in ids}
        statement = (
            select(owner_id, aliased(listed, visible))
            .where(owner_id.in_(ids))
            .order_by(owner_id, visible.c.id)
        )
        owned_rows = (await session.execute(statement)).all()
        pictures = await listed.get_pictures(session, [row for _, row in owned_rows])
        chips = {row_id: [] for row_id in ids}
        for row_id, row in owned_rows:
            chips[row_id].append(column.get_title_cell(row, image=pictures.get(row.id)))
        return chips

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
        # The sign-in is the key of its row, so the row goes with it.
        return [ForeignKey("vault.id", ondelete="CASCADE")]

    async def check_given(self, session: AsyncSession, value):
        # The card of a service uses the records of the catalog, which hold these types.
        from druks.services.constants import NO_SIGN_IN_CLIENT  # noqa: PLC0415
        from druks.services.exceptions import ServiceNotConnectedError  # noqa: PLC0415

        service = self.service
        if not await service.has_sign_in(session):
            raise ServiceNotConnectedError(
                service.slug, NO_SIGN_IN_CLIENT.format(title=service.title)
            )
        # Only the sign-ins of the caller, so nobody names the sign-in of another person.
        account = await Account.get_current(session)
        connections = await service.list_for_account(account)
        for connection in connections:
            if connection.login.casefold() == value.casefold():
                return connection.id
        logins = ", ".join(connection.login for connection in connections if connection.login)
        raise RowRefusedError(
            f"You have no sign-in to {service.slug} as '{value}'. Connect it in "
            f"Settings, or give one of your sign-ins: {logins or 'none'}."
        )

    def get_form_value(
        self, row: "RecordRow", column: "FieldColumn"
    ) -> tuple[pydantic.JsonValue, ui.Link | None]:
        return row.key, None

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        connections = await self.service.list_for_account(form.account)
        return sort_options(
            ui.Option(connection.login, value=connection.login)
            for connection in connections
            # A body takes the login of a sign-in, so one with no login is no option.
            if connection.login
        )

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

    async def get_account_ids(self, value) -> str | list[str | None]:
        """``value`` with the ID of each account that it gives. A value gives an account by its
        ID, or by its name with no case. Raises ``RowRefusedError``, which lists the accounts,
        for a value that gives no account and for a name that two accounts have."""
        service = self.service
        accounts = await service.list_granted_accounts()
        account_ids = []
        for name in self.entry.list_items(value):
            # A ``forEach`` step gives null for a call that left the output out.
            # ast-grep-ignore: rule-2
            if name is None or name in accounts:
                account_ids.append(name)
                continue
            # An empty text gives no account.
            named_ids = [
                account_id
                for account_id, account_name in accounts.items()
                if name and account_name.casefold() == name.casefold()
            ]
            if len(named_ids) != 1:
                fix = f"Install {service.title} in Settings → Connections."
                if accounts:
                    offered = ", ".join(
                        f"{account_name} ({account_id})"
                        for account_id, account_name in accounts.items()
                    )
                    fix = f"Give one of these accounts: {offered}."
                raise RowRefusedError(
                    f"'{self.entry.name}' holds '{name}', which is not the ID or the "
                    f"name of one account of {service.title}. {fix}"
                )
            account_ids += named_ids
        return account_ids if self.entry.many else account_ids[0]

    def get_value_cell(self, value, cells: "ValueCells", day: date | None) -> ui.Value:
        # Names that nobody read say nothing about the account. Names with no such id say
        # that the install lost it.
        # ast-grep-ignore: rule-2
        if cells.account_names is None:
            return ui.TextValue(str(value))
        return ui.TextValue(cells.account_names.get(value) or "Account removed")

    def get_list_cell(self, texts: list[str]) -> ui.TextValue:
        return ui.TextValue(", ".join(text for text in texts if text))

    def get_row_cell(self, row: "RecordRow", column: "FieldColumn", day: date | None) -> ui.Value:
        if not column.account_names:
            return ui.TextValue("Not connected")
        return super().get_row_cell(row, column, day)

    async def list_options(
        self, form: "FormFields", default, link: ui.Link | None
    ) -> list[ui.Option] | None:
        names = await self.load_account_names()
        options = sort_options(
            ui.Option(name, value=account_id) for account_id, name in names.items()
        )
        # A number tells two accounts with the same name apart.
        name_counts = Counter(names.values())
        numbers = Counter()
        for option in options:
            name = option.label
            if name_counts[name] > 1:
                numbers[name] += 1
                option.label = f"{name} · {numbers[name]}"
        return options

    def get_input_options(self, form: "FormFields") -> dict:
        return {
            "type": "account",
            "service": self.service.title,
            "install": True,
            "connect": form.get_install_url(),
        }
