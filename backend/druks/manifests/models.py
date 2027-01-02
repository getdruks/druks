import datetime
import sys
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import ClassVar, Self
from zoneinfo import ZoneInfo

from dbos import EnqueueOptions
from psycopg.errors import UniqueViolation
from sqlalchemy import (
    ColumnElement,
    ForeignKey,
    FromClause,
    RowMapping,
    Select,
    String,
    Subquery,
    Text,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    inspect,
    null,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError, MultipleResultsFound, NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column

from druks import registry, ui
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps import App
from druks.core.utils.time import format_time
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction
from druks.durable.exceptions import FatalError
from druks.exceptions import ValidationError
from druks.files import File
from druks.files.models import FileRecord
from druks.models import Base, StoredSubject
from druks.services import Connection

from . import constants, schemas, spec
from .exceptions import KeyTakenError, RowNotFoundError, RowRefusedError
from .field_types import FileType, Number, UserType
from .python_types import is_empty_need


class WatcherPosition(Base):
    """Where a Watcher file stopped for one vault row: a sign-in that it polls, or the
    card of the service that it polls. The call or the poll of the file decides what a
    position is, and Druks only gives it back at the next tick. ``run_id`` names the run
    that wrote the position, so a run writes only over the position that it read."""

    __tablename__ = "watcher_positions"

    name: Mapped[str] = mapped_column(primary_key=True)
    secret_id: Mapped[str] = mapped_column(
        ForeignKey("vault.id", ondelete="CASCADE"), primary_key=True
    )
    position = mapped_column(JSONB(none_as_null=True), nullable=True)
    run_id: Mapped[str]
    updated_at: Mapped[datetime.datetime] = mapped_column(
        default=Base.utc_now, onupdate=Base.utc_now
    )


async def list_users(session: AsyncSession, app: type[App] | None) -> list[Account]:
    """The users that a ``user`` value can name: each account that signs in and can use
    ``app``, by username. Each account that signs in can use a Workflow file, which has
    no app."""
    accounts = await Account.list_operators(session)
    users = [account for account in accounts if not app or await account.can_use_app(app)]
    return sorted(users, key=lambda account: account.username.casefold())


def get_granted_account_id(accounts: dict[str, str], name: str | None) -> str | None:
    """The ID of the account of ``accounts`` that ``name`` gives: an ID stays, and a name
    that one account has, with no case, gives the ID of that account. Each other value
    stays as it is, and ``check_granted_accounts`` refuses it."""
    # A ``forEach`` step gives null for a call that left the output out.
    if not name or name in accounts:
        return name
    named_ids = [
        account_id
        for account_id, account_name in accounts.items()
        if account_name.casefold() == name.casefold()
    ]
    return named_ids[0] if len(named_ids) == 1 else name


async def check_granted_accounts(declarations: Iterable[spec.Entry], values: dict) -> dict:
    """``values`` with the ID of an account in place of each value typed with a service
    whose install grants Druks accounts at the provider. A value gives an account by its
    ID, or by its name with no case. Raises ``RowRefusedError``, which lists the accounts,
    for a value that gives no account and for a name that two accounts have.
    ``declarations`` gives the part that types each name: the fields of a record for a
    save, the inputs of a workflow for a start."""
    checked = dict(values)
    for declaration in declarations:
        service = declaration.find_account_service()
        given = values.get(declaration.name)
        # Null empties the field, and an empty text gives no account.
        # ast-grep-ignore: rule-2
        if not service or given is None:
            continue
        accounts = await service.list_granted_accounts()
        account_ids = [
            get_granted_account_id(accounts, name) for name in declaration.list_items(given)
        ]
        for account_id in account_ids:
            # ast-grep-ignore: rule-2
            if account_id is not None and account_id not in accounts:
                fix = f"Install {service.title} in Settings → Connections."
                if accounts:
                    offered = ", ".join(f"{name} ({each})" for each, name in accounts.items())
                    fix = f"Give one of these accounts: {offered}."
                raise RowRefusedError(
                    f"'{declaration.name}' holds '{account_id}', which is not the ID or the "
                    f"name of one account of {service.title}. {fix}"
                )
        checked[declaration.name] = account_ids if declaration.many else account_ids[0]
    return checked


class Changes(dict[tuple[str, int], set[str]]):
    """The rows that a write changed: for each, by the name of its record and its id, the
    names that match in ``onRecordChange``. Each write of a row gives one."""

    def add(self, record: spec.Record, row_id: int, field_names: Iterable[str]) -> None:
        """Add the row of ``record`` with the id ``row_id``, whose fields ``field_names``
        changed. A row that lists rows changes in its list when one joins or leaves it."""
        names = self.setdefault((record.name, row_id), {record.name})
        names.update(f"{record.name}.{name}" for name in field_names)

    async def list_listening_rows(
        self, session: AsyncSession, app: type[App]
    ) -> list[tuple[spec.AppWorkflow, int]]:
        """Each workflow of ``app`` that these changes start, with the id of the row that
        it starts on.

        A workflow can name the record R or a field of R that changed. A workflow on R
        starts on the changed row. A workflow on another record starts on each of its rows
        that link to the changed row: through a field typed with R, or through a ``many``
        field that lists the changed row. A workflow starts at most once on a row."""
        module = sys.modules[f"{app.package}.manifest"]
        listening = {}
        for workflow in app.manifest.workflows:
            for (record_name, row_id), names in self.items():
                if names.isdisjoint(workflow.runs.on_record_change):
                    continue
                row_ids = [row_id]
                if workflow.record != record_name:
                    model = getattr(module, workflow.record)
                    row_ids = await model.list_linking_ids(session, record_name, row_id)
                for each in row_ids:
                    listening[workflow.name, each] = (workflow, each)
        return list(listening.values())


@dataclass(frozen=True)
class EmptyNeed:
    """An entry of the ``needs`` of a workflow that has no value: ``field``, of the row of
    ``model`` with the id ``row_id``. An input that the start did not give has no row."""

    path: str
    field: spec.Entry
    model: "type[RecordRow] | None" = None
    row_id: int | None = None

    def get_label(self) -> str:
        label = f"the {self.field.get_label()}"
        if self.model:
            label += f" of the {self.model.record.get_label()}"
        return label

    async def get_edit_link(self, session: AsyncSession) -> ui.Link | None:
        """The edit page of the row that lacks the value, when the caller can give the value
        there."""
        if not self.model or not self.model.has_page() or not self.field.editable:
            return
        row = await session.get(self.model, self.row_id)
        if row.is_visible_to(await Account.get_current(session)):
            return ui.Link(
                self.model.record.action_label("Edit"),
                page=row.subject_type,
                arguments={"row_id": str(row.id), "edit": "1"},
                tone="primary",
            )


class RecordRow:
    """What the table class of a record of an App file adds to its base: the record, each
    read and each write of its rows, and the SQL of a list, a calendar, a chart and a
    counted field. A route and a step write a row through these methods. A value that the
    row cannot take raises ``RowRefusedError``."""

    record: ClassVar[spec.Record]
    records: ClassVar[dict[str, spec.Record]]

    def __str__(self) -> str:
        return self.get_title(datetime.UTC)

    def key_text(self) -> str:
        key = self.record.key_field
        return str(self.read_value(key.name))

    def title_source(self) -> spec.Field | None:
        """The field that names this row, including a fallback text or time. A hidden
        field is no fallback."""
        if field := self.record.naming_field:
            return field
        fallbacks = [field for field in self.record.stored_fields if not field.is_hidden]
        for field in fallbacks:
            if field.type == "text" and not field.many and not field.is_status:
                text = self.read_value(field.name)
                if text and text.strip() and len(text.splitlines()) == 1:
                    return field
        return next(
            (
                field
                for field in fallbacks
                if field.type == "time" and not field.many and self.read_value(field.name)
            ),
            None,
        )

    def get_title(self, zone: datetime.tzinfo) -> str:
        record = self.record
        field = self.title_source()
        if not field:
            return f"Untitled {record.get_label()}"
        value = self.read_value(field.name)
        if field.title and not (value and value.strip()):
            return f"Untitled {record.get_label()}"
        if field.key:
            return format_time(value, zone) if field.type == "time" else self.key_text()
        if field.type == "time":
            return f"{record.get_label()} of {format_time(value, zone, inline=True)}"
        return spec.choice_label(value) if field.choices else value

    @staticmethod
    def get_class(app: type[App], name: str) -> type["RecordRow"]:
        """The table class of the record ``name`` of the App file of ``app``."""
        return getattr(sys.modules[f"{app.package}.manifest"], name)

    @classmethod
    def get_model(cls, name: str) -> type[Self]:
        """The table class of the record ``name`` of the same App file."""
        return getattr(sys.modules[cls.__module__], name)

    @classmethod
    def get_app(cls) -> type[App]:
        """The app of the App file that declares the record."""
        return registry.get_app_by_module(cls.__module__)

    @classmethod
    def list_owners(cls) -> list[tuple[spec.Record, spec.Field]]:
        """Each record that lists rows of this record, with the field that lists them. A
        row has one link column for each, so a row can be in the list of more than one."""
        return [
            (owner, field)
            for owner in cls.records.values()
            if (field := owner.find_list_of(cls.record))
        ]

    @classmethod
    def has_page(cls) -> bool:
        """Whether each row has a page. The loader makes only such a record a subject."""
        return issubclass(cls, StoredSubject)

    def read_value(self, name: str):
        """The value of the field ``name``. Python knows a column by another name than the
        field, as ``loader.declare_records`` says."""
        column = self.__table__.c[name]
        return getattr(self, inspect(type(self)).get_property_by_column(column).key)

    async def get_owner(self) -> Self | None:
        """The row that lists this row in a ``many`` field, if one does."""
        for owner, _ in self.list_owners():
            if owner_id := getattr(self, owner.link_column):
                return await self.session.get(self.get_model(owner.name), owner_id)

    def get_owner_changes(self) -> Changes:
        """The changes to each row that lists this row, when it joins or leaves the lists."""
        changed = Changes()
        for owner, field in self.list_owners():
            if owner_id := getattr(self, owner.link_column):
                changed.add(owner, owner_id, [field.name])
        return changed

    async def list_related_subjects(self, account: Account | None) -> list[StoredSubject]:
        """The rows with a page that ``account`` sees above this row and below it in the
        lists of the App file: the row that lists it, the row that lists that one, and so
        on, and each row that it lists, at any depth. A row beside it, in the same list,
        is not one of them."""
        related = []
        above = self
        while above := await above.get_owner():
            related.append(above)
        return [
            row for row in related if row.has_page() and row.is_visible_to(account)
        ] + await self.list_descendants(account)

    async def list_descendants(self, account: Account | None) -> list[StoredSubject]:
        """Rows below this one with a page the reader can open."""
        related = []
        lists = [(self.record, [self.id])]
        while lists:
            owner, ids = lists.pop()
            for field in owner.fields:
                if not field.lists_rows(self.records):
                    continue
                listed = self.get_model(field.type)
                link = listed.__table__.c[owner.link_column]
                below = (await self.session.scalars(select(listed).where(link.in_(ids)))).all()
                if below:
                    lists.append((listed.record, [row.id for row in below]))
                    related.extend(below)
        return [row for row in related if row.has_page() and row.is_visible_to(account)]

    @classmethod
    async def get_counted_numbers(
        cls,
        session: AsyncSession,
        fields: Sequence[spec.Field],
        ids: Sequence[int],
        account: Account | None,
    ) -> dict[int, dict[str, int | float | None]]:
        """The number of each counted field of ``fields`` for each row of ``ids``, over the
        rows that ``account`` sees, by the id of the row and the name of the field. One
        statement reads them all."""
        numbers = {row_id: {} for row_id in ids}
        if fields and ids:
            table = cls.__table__
            columns = [cls.get_field_value(field, table, account) for field in fields]
            statement = select(table.c.id, *columns).where(table.c.id.in_(ids))
            names = [field.name for field in fields]
            for row_id, *counted in await session.execute(statement):
                numbers[row_id] = dict(zip(names, counted, strict=True))
        return numbers

    @classmethod
    async def get_row_values(
        cls,
        session: AsyncSession,
        rows: Sequence[Self],
        account: Account | None,
        counted: Sequence[spec.Field],
    ) -> dict[int, dict]:
        """The fields of each of ``rows`` that a template reads as ``record.<name>``, by the
        id of the row: each field that holds one plain value, and the number of each field
        of ``counted``, as ``get_counted_numbers`` gives it."""
        values = await cls.get_counted_numbers(session, counted, [row.id for row in rows], account)
        for row in rows:
            for field in cls.record.stored_fields:
                if field.holds_one_plain_value:
                    values[row.id][field.name] = row.read_value(field.name)
        return values

    @classmethod
    async def get_pictures(cls, session: AsyncSession, rows: Sequence[Self]) -> dict[int, File]:
        """The picture of each of ``rows`` that has one, by the id of the row: the file of
        the ``image`` field of the record, unless someone deleted it."""
        pictures = {}
        if image := cls.record.image_field:
            pictures = {row.id: file for row in rows if (file := row.read_value(image.name))}
        deleted = await FileRecord.list_deleted_ids(
            session, [file.id for file in pictures.values()]
        )
        return {row_id: file for row_id, file in pictures.items() if file.id not in deleted}

    @classmethod
    def select_list_rows(
        cls,
        account: Account | None,
        work: Subquery,
        table: spec.Table,
        owner: StoredSubject | None,
        *,
        capped: bool,
        related: Select | None,
    ) -> Select:
        """Order every visible row before the cut. Explicit groups stay together,
        even when work is waiting inside one of them."""
        rows = cls.get_visible_rows(account, owner)
        order, joins = cls.get_list_order(
            account, rows, work, table, owner, capped=capped, related=related
        )
        statement = select(aliased(cls, rows)).order_by(*order)
        for target, condition in joins:
            statement = statement.outerjoin(target, condition)
        return statement

    @classmethod
    def get_list_order(
        cls,
        account: Account | None,
        rows: Subquery,
        work: Subquery,
        table: spec.Table,
        owner: StoredSubject | None,
        *,
        capped: bool,
        related: Select | None,
    ) -> tuple[list[ColumnElement], list[tuple[FromClause, ColumnElement]]]:
        """The order of ``rows`` in the list, and each table that the order reads with
        the condition that joins it to ``rows``."""
        fields = cls.record.fields_by_name
        order = []
        joins = []
        if table.group and table.group != "status":
            group = fields[table.group]
            column = rows.c[group.name]
            if group.links_to_row(cls.records):
                linked = cls.get_model(group.type)
                linked_rows = linked.get_visible_rows(account)
                title = cast(linked_rows.c[linked.record.key_field.name], Text)
                if title_field := linked.record.title_field:
                    title = func.coalesce(func.nullif(linked_rows.c[title_field.name], ""), title)
                order.extend([title.nulls_last(), linked_rows.c.id.nulls_last()])
                joins.append((linked_rows, linked_rows.c.id == column))
            elif group.choices:
                positions = {choice: index for index, choice in enumerate(group.choices)}
                order.append(case(positions, value=column).nulls_last())
            else:
                day = func.date(func.timezone(Account.get_local_timezone(account), column))
                if table.sort and table.sort[0] == f"-{group.name}":
                    day = day.desc()
                order.append(day.nulls_last())
        if cls.has_page():
            joins.append((work, work.c.subject_id == cast(rows.c.id, Text)))
            # An in-place answer keeps its row in the ordinary sort. Only give
            # questions priority here when a cut or explicit groups require it.
            if capped or table.group and not owner:
                order.append(
                    case((work.c.needs_answer, 0), (work.c.run_id.is_not(None), 1), else_=2)
                )
        # ast-grep-ignore: rule-2 -- SQL expressions have no truth value.
        if related is not None:
            order.append(rows.c.id.in_(related).desc())
        for name in table.sort:
            field = fields[name.removeprefix("-")]
            value = cls.get_field_value(field, rows, account)
            if field.choices:
                value = case(
                    {choice: index for index, choice in enumerate(field.choices)}, value=value
                )
            if name.startswith("-"):
                value = value.desc()
            order.append(value.nulls_last())
        if cls.has_page():
            order.append(case((work.c.needs_answer, work.c.input_requested_at)).nulls_last())
            if not table.sort:
                order.extend([rows.c.updated_at.desc(), rows.c.id.desc()])
        return [*order, rows.c.id], joins

    @classmethod
    def select_chart_rows(
        cls,
        account: Account | None,
        chart: spec.Chart,
        work: Subquery,
        table: spec.Table,
        owner: StoredSubject | None,
    ) -> Subquery:
        """One row for each visible row: its ``id``, its ``place`` in the list, its stored
        category as ``key``, and its number for each series as ``n0``, ``n1`` and so on.
        An empty text is no category."""
        fields = cls.record.fields_by_name
        rows = cls.get_visible_rows(account, owner)
        order, joins = cls.get_list_order(
            account, rows, work, table, owner, capped=False, related=None
        )
        category = fields[chart.categories]
        key = cls.get_field_value(category, rows, account)
        if not category.is_counted and category.type not in (
            "number",
            "time",
            "user",
            *cls.records,
        ):
            key = func.nullif(key, "")
        numbers = [
            cls.get_field_value(fields[name], rows, account).label(f"n{index}")
            for index, name in enumerate(chart.series)
        ]
        statement = select(
            rows.c.id,
            func.row_number().over(order_by=order).label("place"),
            key.label("key"),
            *numbers,
        )
        for target, condition in joins:
            statement = statement.outerjoin(target, condition)
        return statement.subquery()

    @classmethod
    def select_calendar_rows(
        cls,
        account: Account | None,
        calendar: spec.Calendar,
        owner: StoredSubject | None = None,
    ) -> Select:
        """One visible row, localizable moment and optional listed row per event.
        A left join keeps owners without a dated, visible child for the undated list."""
        visible = cls.get_visible_rows(account, owner)
        row = aliased(cls, visible)
        holder, listed_field = cls.record.find_listed_field(calendar.time, cls.records)
        if holder:
            rows = cls.get_model(holder.type).get_visible_rows(account)
            link = rows.c[cls.record.link_column]
            value = rows.c[listed_field.name]
            return (
                select(row, value.label("moment"), aliased(cls.get_model(holder.type), rows))
                .outerjoin(rows, (link == visible.c.id) & value.is_not(None))
                .order_by(value, visible.c.id, rows.c.id)
            )
        value = visible.c[calendar.time]
        return select(row, value.label("moment"), null()).order_by(value, visible.c.id)

    @classmethod
    def get_visible_rows(
        cls, account: Account | None, owner: StoredSubject | None = None
    ) -> Subquery:
        """The rows that ``account`` sees, limited to those that ``owner`` lists when
        given. A record can count its own rows, so each read needs its own name."""
        rows = select(cls.__table__)
        if owner:
            rows = rows.where(cls.__table__.c[owner.record.link_column] == owner.id)
        if cls.has_page():
            rows = rows.where(cls.is_visible_to(account))
        elif cls.record.holds_a_sign_in(cls.records):
            # A record without a page is not a subject. Its sign-in names the owner.
            key = cls.__table__.c[cls.record.key_field.name]
            rows = rows.where(Connection.is_owned_by(key, account))
        return rows.subquery()

    @classmethod
    async def get_id_by_name(cls, session: AsyncSession, account: Account, name: str) -> int:
        """The id of the one row that ``account`` sees with ``name`` as its title or its key,
        in upper or lower case, or else as its id."""
        fields = [field for field in (cls.record.title_field, cls.record.key_field) if field]
        names = [func.lower(cast(cls.__table__.c[field.name], Text)) for field in fields]
        # A second id is enough to show that the name is not unique.
        ids = select(cls.id).where(cls.is_visible_to(account)).limit(2)
        try:
            # The order with the number 1 can have the id 2, so the name comes first.
            named = await session.scalars(ids.where(func.lower(name).in_(names)))
            if row_id := named.one_or_none():
                return row_id
            return (await session.scalars(ids.where(cast(cls.id, Text) == name))).one()
        except (MultipleResultsFound, NoResultFound) as error:
            raise ValidationError(
                f"'{name}' does not name exactly one {cls.record.get_label()}. Check the "
                "name, or give the number at the end of the address of its page."
            ) from error

    @classmethod
    def get_field_value(
        cls, field: spec.Field, row: FromClause, account: Account | None
    ) -> ColumnElement:
        """The value of ``field`` for ``row``, a row of this record in a query: its
        column, or the number of a counted field."""
        if field.is_counted:
            return cls.select_counted_field(field, account, row).scalar_subquery()
        return row.c[field.name]

    @classmethod
    def select_counted_field(
        cls, field: spec.Field, account: Account | None, row: FromClause | None = None
    ) -> Select:
        """The number of the counted ``field``, over the rows that ``account`` sees. With
        ``row``, a row of this record in an outer query, it is the number of that row.
        With none, ``field`` is a field of the app, and this record starts its path."""
        holder = None
        # A table has no truth value.
        # ast-grep-ignore: rule-2
        if row is not None:
            holder = cls.record
        visited, last_field = field.find_count_path(holder, cls.records)
        first, *listed = visited
        model = cls.get_model(first.name)
        target = model.get_visible_rows(account)
        rows = target
        conditions = []
        if field.path.partition(".")[0] not in cls.records:
            # The path starts at a list of the row.
            conditions.append(target.c[holder.link_column] == row.c.id)
        for record in listed:
            link = model.record.link_column
            model = cls.get_model(record.name)
            child = model.get_visible_rows(account)
            rows = rows.join(child, child.c[link] == target.c.id)
            target = child
        if field.days:
            conditions.append(
                target.c.created_at >= func.now() - datetime.timedelta(days=field.days)
            )
        fields = model.record.fields_by_name
        for name in field.where:
            column = model.get_field_value(fields[name], target, account)
            expected = field.get_where_value(name, holder)
            if type(expected) is spec.Field and expected.many:
                # The rows that the row of the outer query lists.
                listed_rows = cls.get_model(expected.type).get_visible_rows(account)
                ids = select(listed_rows.c.id).where(listed_rows.c[holder.link_column] == row.c.id)
                conditions.append(column.in_(ids.correlate(row)))
            elif type(expected) is spec.Field:
                conditions.append(column == cls.get_field_value(expected, row, account))
            elif fields[name].links_to_row(cls.records):
                # A link holds the id of a row, and the file names the row by its key.
                linked = cls.get_model(fields[name].type)
                linked_rows = linked.get_visible_rows(account)
                key = linked_rows.c[linked.record.key_field.name]
                conditions.append(column.in_(select(linked_rows.c.id).where(key == expected)))
            else:
                conditions.append(column == expected)
        if last_field:
            column = model.get_field_value(last_field, target, account)
            if field.count:
                number = func.count(column.distinct())
            elif field.median:
                number = cast(func.percentile_cont(0.5).within_group(column), Number)
            elif field.sum:
                number = cast(func.sum(column), Number)
            else:
                number = func.max(column)
        else:
            number = func.count()
        # The number reads the row of the outer query, and no other table of it.
        return select(number).select_from(rows).where(*conditions).correlate(row)

    @classmethod
    def is_visible_to_guest(cls, rows: FromClause, guest: str | None) -> ColumnElement[bool]:
        """Whether ``guest`` sees a row of ``rows``, the table of the record or some of its
        rows: a guest sees the rows that name the guest in the ``guest`` field. An operator
        and a step have no guest, and this rule hides no row from them."""
        if not guest:
            return true()
        if field := cls.record.guest_field:
            return rows.c[field.name] == guest
        return false()

    async def is_seen_by_guest(self, session: AsyncSession, guest: str | None) -> bool:
        """Whether ``guest`` sees this row, as ``is_visible_to_guest`` says."""
        model = type(self)
        is_visible = model.is_visible_to_guest(model.__table__, guest)
        return await session.scalar(select(exists().where(model.id == self.id, is_visible)))

    @classmethod
    async def get_visible_row(cls, session: AsyncSession, row_id: int, guest: str | None) -> Self:
        """The row with the id ``row_id``. Raises ``RowNotFoundError`` for an id that names
        no row, and for a row that the caller does not see, so the answer does not tell that
        the row exists."""
        account = await Account.get_current(session)
        row = await session.scalar(
            select(cls).where(
                cls.id == row_id,
                cls.is_visible_to(account),
                cls.is_visible_to_guest(cls.__table__, guest),
            )
        )
        if not row:
            raise RowNotFoundError(
                f"Druks has no {cls.record.get_label()} with the id {row_id}. Give the id of a row."
            )
        return row

    @classmethod
    def select_rows(cls, rows: FromClause) -> Select:
        """A query of ``rows``, the table of the record or some of its rows. A ``user`` field
        gives the username of its account, in place of the id that the column holds."""
        fields = cls.record.fields_by_name
        columns = []
        for column in rows.c:
            if field := fields.get(column.name):
                column = field.get_type(cls.records).select_value(column)
            columns.append(column)
        return select(*columns)

    @classmethod
    def list_row_fields(cls, rows: Iterable[RowMapping]) -> list[dict]:
        """The fields of the record that are columns of each of ``rows``, the rows of one
        ``select_rows``, by name. A file gives its id, its name, its size and its content type.
        An approval gives the person and the time only while the row holds the values that the
        person saw."""
        types = {field.name: field.get_type(cls.records) for field in cls.record.fields}
        return [
            {
                name: field_type.get_read_value(row, cls.record)
                for name, field_type in types.items()
                if name in row
            }
            for row in rows
        ]

    @classmethod
    async def read_fields(cls, session: AsyncSession, row_id: int) -> dict:
        """The fields of the row with the id ``row_id``, by name, as a step reads them. A link
        holds the fields of the linked row, and a ``many`` field that lists a record holds its
        rows. A link inside a linked or listed row holds the id of its row. Each row gives
        what ``list_row_fields`` gives."""
        table = cls.__table__
        row = (await session.execute(cls.select_rows(table).where(table.c.id == row_id))).mappings()
        [values] = cls.list_row_fields([row.one()])
        for field in cls.record.stored_fields:
            values[field.name] = await field.get_type(cls.records).read_rows(
                session, cls, row_id, values.get(field.name)
            )
        return values

    @classmethod
    async def find_empty_need(
        cls,
        session: AsyncSession,
        need: str,
        row_id: int,
        path: list[str],
        *,
        started: Self | None,
        given: dict,
    ) -> EmptyNeed | None:
        """The field without a value at ``path`` of the row with the id ``row_id``, for the
        entry ``need`` of the ``needs`` of a workflow. ``path`` holds the names of fields, each
        but the last one a link. A path that ends at a list reads its rows, and an empty path
        reads the row itself, which has a value. An approval on ``started``, the row of a start,
        is read with the values ``given``, because the start writes its inputs to this row
        before the first step."""
        model = cls
        for name in path:
            field = model.record.fields_by_name[name]
            is_started = type(started) is model and started.id == row_id
            value = await field.get_type(cls.records).read_from(
                session, model, row_id, given if is_started else {}
            )
            if is_empty_need(value):
                return EmptyNeed(need, field, model, row_id)
            if not field.links_to_row(cls.records):
                return
            # A link holds the id of a linked row, so the read goes on in that row.
            model, row_id = cls.get_model(field.type), value

    @classmethod
    async def read_keys(
        cls, session: AsyncSession, row_ids: Sequence[int | None], guest: str | None
    ) -> dict[int, str | None]:
        """The key of each row of ``row_ids`` that ``guest`` sees, by its id, as a link input
        needs it. A row of a record with no key field shows itself by its title or by its
        record and its id, so its key is None."""
        table = cls.__table__
        row_ids = [row_id for row_id in row_ids if row_id]
        key = cls.record.key_field
        visible = cls.is_visible_to_guest(table, guest)
        if not key:
            if guest:
                query = select(table.c.id).where(table.c.id.in_(row_ids), visible)
                return dict.fromkeys(await session.scalars(query))
            return dict.fromkeys(row_ids)
        found = await session.execute(
            select(table.c.id, table.c[key.name]).where(table.c.id.in_(row_ids), visible)
        )
        return {row_id: str(value) for row_id, value in found.all()}

    @classmethod
    async def list_rows(
        cls, session: AsyncSession, query: schemas.ListQuery, guest: str | None
    ) -> tuple[list[dict], int | None]:
        """The rows that ``query`` names and that the caller sees, newest first by id, and
        the id to read on from while older rows are left.

        A row holds its ``id``, its ``key``, the ``owner`` row that lists it, and its
        ``fields`` by name. A link holds the id and the key of the linked row, and each other
        field holds what ``list_row_fields`` gives. The rows that a ``many`` field lists are rows
        of their own, so the list of their record gives them. A markdown field is in a row
        only for a query with ``key``, because a page of long texts would be too long an
        answer. A row whose key is a sign-in shows the login of the sign-in, never its id."""
        key = cls.record.key_field
        given = query.model_fields_set
        visible = cls.get_visible_rows(await Account.get_current(session))
        newest = (
            cls.select_rows(visible)
            .where(cls.is_visible_to_guest(visible, guest))
            .order_by(visible.c.id.desc())
        )
        statement = newest.limit(query.limit + 1)
        if query.before:
            statement = statement.where(visible.c.id < query.before)
        if "key" in given:
            statement = statement.where(visible.c[key.name] == query.key)
        if "search" in given:
            # No B-tree index finds a text inside a key, so a search reads the whole table,
            # about 100 ms on 100,000 rows. A trigram index would need the pg_trgm extension.
            statement = statement.where(
                cast(visible.c[key.name], String).icontains(query.search, autoescape=True)
            )
        rows = (await session.execute(statement)).mappings().all()
        next_cursor = rows[query.limit - 1]["id"] if len(rows) > query.limit else None
        rows = rows[: query.limit]
        owner_links = {owner.name: owner.link_column for owner, _ in cls.list_owners()}
        links = cls.record.list_link_fields(cls.records)
        # Two links can name one record, so the ids of each record are read together.
        row_ids = {name: [row[column] for row in rows] for name, column in owner_links.items()}
        for link in links:
            row_ids[link.type] = row_ids.get(link.type, []) + [row[link.name] for row in rows]
        keys = {
            name: await cls.get_model(name).read_keys(session, ids, guest)
            for name, ids in row_ids.items()
        }
        own_keys = {row["id"]: key and str(row[key.name]) for row in rows}
        if cls.record.holds_a_sign_in(cls.records):
            # The key column holds the id of the sign-in, and the row shows its login.
            signed_in = select(cls).where(cls.id.in_(own_keys))
            own_keys = {row.id: str(row) for row in await session.scalars(signed_in)}
        shown = [
            field
            for field in cls.record.list_column_fields(cls.records)
            if "key" in given or not field.get_type(cls.records).is_document
        ]
        listed = []
        for row, values in zip(rows, cls.list_row_fields(rows), strict=True):
            fields = {field.name: values[field.name] for field in shown}
            if key and key.name in fields:
                fields[key.name] = own_keys[row["id"]]
            for link in links:
                linked_id = row[link.name]
                fields[link.name] = None
                if linked_id in keys[link.type]:
                    fields[link.name] = {"id": linked_id, "key": keys[link.type][linked_id]}
            owner = next(
                (
                    {"record": name, "id": row[column], "key": keys[name][row[column]]}
                    for name, column in owner_links.items()
                    if row[column] in keys[name]
                ),
                None,
            )
            listed.append(
                {"id": row["id"], "key": own_keys[row["id"]], "owner": owner, "fields": fields}
            )
        return listed, next_cursor

    @classmethod
    async def list_linking_ids(
        cls, session: AsyncSession, record_name: str, row_id: int
    ) -> list[int]:
        """The id of each row that links to the row of the record ``record_name`` with the id
        ``row_id``: through a link field, or through a ``many`` field that lists the row."""
        table = cls.__table__
        row_ids = []
        for field in cls.record.fields:
            if field.type != record_name:
                continue
            if field.many:
                # A listed row names the row that lists it.
                listed = cls.get_model(record_name).__table__
                query = select(listed.c[cls.record.link_column]).where(listed.c.id == row_id)
            else:
                query = select(table.c.id).where(table.c[field.name] == row_id).order_by(table.c.id)
            row_ids += [found for found in (await session.scalars(query)).all() if found]
        return row_ids

    @classmethod
    async def find_row_id(
        cls,
        session: AsyncSession,
        name: str,
        value: object,
        *,
        field: spec.Field | None = None,
        guest: str | None = None,
    ) -> int:
        """The id of the row whose ``field`` holds ``value``, which the link ``name`` gives.
        Without ``field``, the key of the record finds the row. Raises ``RowRefusedError`` for
        a value that names no row that ``guest`` sees, or more than one."""
        table = cls.__table__
        field = field or cls.record.key_field
        kind = "key" if field.key else "value"
        # The key of a listed record is unique only among the rows of one owner row, and a
        # field that is no key is not unique, so a value can name more than one row.
        query = select(table.c.id).where(
            table.c[field.name] == value, cls.is_visible_to_guest(table, guest)
        )
        row_ids = (await session.scalars(query.limit(2))).all()
        if len(row_ids) != 1:
            found = "more than one row" if row_ids else "no row"
            raise RowRefusedError(
                f"'{name}' gives the {kind} '{value}', and it names {found} of "
                f"'{cls.record.get_label()}'. Give the {kind} of one row."
            )
        return row_ids[0]

    @classmethod
    async def check_agents(cls, session: AsyncSession, values: dict) -> None:
        """Refuse ``values``, by the names of the fields, when a field of the type ``agent``
        holds a slug that is not the slug of a public agent."""
        # Cycle: druks.agents.models -> manifests.folder -> manifests.check -> this module.
        from druks.agents.models import Agent  # noqa: PLC0415

        field_by_slug = {}
        for field in cls.record.list_fields_of("agent"):
            # Null empties the field, and an empty text is the slug of no agent.
            # ast-grep-ignore: rule-2
            if (value := values.get(field.name)) is not None:
                # A ``forEach`` step gives null for a call that left the output out.
                # ast-grep-ignore: rule-2
                slugs = [slug for slug in field.list_items(value) if slug is not None]
                field_by_slug |= dict.fromkeys(slugs, field.name)
        if field_by_slug:
            public_slugs = {agent.slug for agent in await Agent.list_public(session)}
            for slug, name in field_by_slug.items():
                if slug not in public_slugs:
                    raise RowRefusedError(
                        f"'{name}' names '{slug}', which is not the slug of a public agent. "
                        "Choose a public agent."
                    )

    @classmethod
    async def check_values(cls, session: AsyncSession, values: dict) -> dict:
        """``values``, by the names of the fields, after the checks that need no other row:
        ``check_agents``, and ``check_granted_accounts``, which puts the ID of an account in
        place of its name."""
        await cls.check_agents(session, values)
        return await check_granted_accounts(cls.record.fields, values)

    @classmethod
    async def get_link_columns(
        cls, session: AsyncSession, values: dict, guest: str | None = None
    ) -> dict:
        """The columns that the links of ``values`` write. A link gives the key of a row that
        ``guest`` sees, and its column takes the id of that row. A record that lists the
        linked record keeps its rows by the column ``_<record>_id``, so that column takes the
        id too."""
        columns = {}
        for link in cls.record.list_link_fields(cls.records):
            if link.name not in values:
                continue
            row_id = None
            # An empty text is a key too, and it names no row.
            # ast-grep-ignore: rule-2
            if values[link.name] is not None:
                row_id = await cls.get_model(link.type).find_row_id(
                    session, link.name, values[link.name], guest=guest
                )
            columns[link.name] = row_id
            owner_link = cls.records[link.type].link_column
            if owner_link in cls.__table__.c:
                columns[owner_link] = row_id
        return columns

    @classmethod
    async def get_user_columns(cls, session: AsyncSession, values: dict) -> dict:
        """The columns that the ``user`` fields of ``values`` write. A value gives a username,
        and its column takes the id of the account, as ``UserType.get_user`` finds it."""
        columns = {}
        for field in cls.record.list_fields_of("user"):
            if field.name in values:
                username = values[field.name]
                columns[field.name] = None
                if username:
                    account = await UserType.get_user(session, cls.get_app(), field.name, username)
                    columns[field.name] = account.id
        return columns

    @classmethod
    async def get_file_columns(cls, session: AsyncSession, values: dict) -> dict:
        """The columns that the ``file`` fields of ``values`` write. A form gives the id of a
        file, and a step gives the file as it reads it, with its id. Each file is one that
        ``FileType.get_file`` finds."""
        columns = {}
        for field in cls.record.list_fields_of("file"):
            if field.name in values:
                file_id = field.get_type(cls.records).get_start_value(values[field.name])
                columns[field.name] = None
                if file_id:
                    columns[field.name] = await FileType.get_file(
                        session, cls.get_app(), field.name, file_id
                    )
        return columns

    @classmethod
    async def get_columns(
        cls, session: AsyncSession, values: dict, guest: str | None = None
    ) -> dict:
        """The columns that ``values``, by the names of the fields, write. A link, a user and
        a file are as ``get_link_columns``, ``get_user_columns`` and ``get_file_columns`` say,
        and each other value is its column. A name that is no column of a field, such as the
        name of a list, writes none."""
        names = {field.name for field in cls.record.list_column_fields(cls.records)}
        columns = {name: value for name, value in values.items() if name in names}
        columns |= await cls.get_link_columns(session, values, guest)
        columns |= await cls.get_user_columns(session, values)
        return columns | await cls.get_file_columns(session, values)

    @classmethod
    def make_key(cls, title: str) -> str:
        """The key of a new row of a record with a title field: the letters and the digits of
        ``title``. Refuse a title with no letter or digit and a key longer than the key field
        permits."""
        name = cls.record.title_field.name
        characters = []
        for character in title.lower():
            if character.isalpha() or character.isdigit():
                characters.append(character)
            else:
                characters.append(" ")
        key = "-".join("".join(characters).split())
        if not key:
            raise RowRefusedError("Give a name with a letter or a digit.", name=name)
        key_field = cls.record.key_field
        limit = key_field.max_length or key_field.get_type(cls.records).max_length
        if limit and len(key) > limit:
            raise RowRefusedError(f"Use a shorter name, at most {limit} characters.", name=name)
        return key

    @classmethod
    @asynccontextmanager
    async def refuse_a_taken_key(
        cls, session: AsyncSession, columns: dict, guest: str | None, existing: Self | None = None
    ) -> AsyncIterator[None]:
        """Write ``columns`` of a row in a savepoint, and raise ``KeyTakenError`` when another
        row has its key. Only that refusal of Postgres is for a person to correct, so each
        other one stays as it is. ``existing`` is the row that an edit changes, and an add has
        none."""
        try:
            async with session.begin_nested():
                yield
        except IntegrityError as error:
            if error.orig.sqlstate != UniqueViolation.sqlstate:
                raise
            key = cls.record.key_field.name
            if not existing or key in columns:
                raise await cls.get_key_refusal(session, columns, guest, existing) from error
            # The key of a listed record is unique only among the rows of one owner row, so a
            # move to the list of another row can find the key there.
            label = cls.record.get_label()
            moved = f"The list that the edit moves the {label} to has a {label} with"
            if cls.record.title_field:
                # The form shows the title and never the key that Druks made from it.
                raise KeyTakenError(f"{moved} this name. Link another row.") from error
            raise KeyTakenError(
                f"{moved} the key '{existing.read_value(key)}'. Link another row, or give "
                "another key."
            ) from error

    @classmethod
    async def get_key_refusal(
        cls, session: AsyncSession, columns: dict, guest: str | None, existing: Self | None
    ) -> KeyTakenError:
        """The refusal of ``columns``, whose key another row has. It links that row when the
        caller sees it, in the same list."""
        record = cls.record
        label = record.get_label()
        field = record.key_field if existing else record.naming_field
        name = "name" if field.title else field.get_label()
        reason = f"A {label} with this {name} exists. Give another {name}."
        if not cls.has_page():
            return KeyTakenError(reason, name=field.name)
        account = await Account.get_current(session)
        table = cls.__table__
        key = record.key_field.name
        query = select(cls).where(
            cls.is_visible_to(account),
            cls.is_visible_to_guest(table, guest),
            table.c[key] == columns[key],
        )
        for owner, _ in cls.list_owners():
            owner_id = columns.get(owner.link_column)
            if existing and owner.link_column not in columns:
                owner_id = getattr(existing, owner.link_column)
            query = query.where(table.c[owner.link_column] == owner_id)
        links = {}
        if row := await session.scalar(query):
            title = row.get_title(ZoneInfo(Account.get_local_timezone(account)))
            links["link"] = ui.Link(
                f"Open “{title}”", page=row.subject_type, arguments={"row_id": str(row.id)}
            )
        return KeyTakenError(reason, name=field.name, links=links)

    @classmethod
    async def add_row(cls, session: AsyncSession, values: dict, guest: str | None) -> Self:
        """Add the row that a form gives in ``values``, and give it. The row of a guest names
        the guest in the ``guest`` field. Its key is no key of another row, as
        ``refuse_a_taken_key`` says."""
        if guest:
            values = values | {cls.record.guest_field.name: guest}
        await cls.check_agents(session, values)
        columns = await cls.get_columns(session, values, guest)
        async with cls.refuse_a_taken_key(session, columns, guest):
            row_id = await cls.insert_columns(session, columns)
        return await session.get(cls, row_id)

    @classmethod
    async def insert_columns(
        cls, session: AsyncSession, columns: dict, *, keeps_stored: bool = False
    ) -> int | None:
        """Add a row with ``columns``, set its timers, and give its id. With ``keeps_stored``,
        a row that has the same key stays as it is, and there is no new id."""
        statement = insert(cls.__table__).values(columns)
        if keeps_stored:
            statement = statement.on_conflict_do_nothing()
        row_id = await session.scalar(statement.returning(cls.__table__.c.id))
        if row_id:
            await cls.set_timers(session, row_id, columns)
        return row_id

    @classmethod
    async def save_columns(
        cls, session: AsyncSession, columns: dict, identity: dict, *, kept: str | None
    ) -> tuple[int | None, Changes]:
        """Add a row with ``columns``, or write them to the row that has the same key, so that
        two saves of one new key make one row. ``identity`` holds the columns that find that
        row, and that row keeps the value that it has in the column ``kept``. Give the id of
        the row when it is new, and what changed. A new row gives no change of another row
        that lists it."""
        row_id = await cls.insert_columns(session, columns, keeps_stored=True)
        if row_id:
            changed = Changes()
            changed.add(cls.record, row_id, cls.list_changed_fields(columns))
            return row_id, changed
        table = cls.__table__
        row_id = await session.scalar(select(table.c.id).filter_by(**identity))
        if kept and await session.scalar(select(table.c[kept]).where(table.c.id == row_id)):
            columns = {name: value for name, value in columns.items() if name != kept}
        return None, await cls.update_columns(session, row_id, columns)

    @classmethod
    async def update_row(
        cls, session: AsyncSession, row_id: int, values: dict, guest: str | None = None
    ) -> Changes:
        """Write ``values``, by the names of the fields, to the row with the id ``row_id``, as
        ``get_columns`` and ``update_columns`` say."""
        values = await cls.check_values(session, values)
        columns = await cls.get_columns(session, values, guest)
        return await cls.update_columns(session, row_id, columns)

    @classmethod
    async def update_columns(cls, session: AsyncSession, row_id: int, columns: dict) -> Changes:
        """Write ``columns`` to the row with the id ``row_id``, as ``write_differing`` says,
        and give what changed. A move between lists also changes both rows that list the
        row."""
        table = cls.__table__
        stored = (await session.execute(select(table).where(table.c.id == row_id))).mappings().one()
        changed = Changes()
        differing = await cls.write_differing(session, stored, columns, changed)
        for owner, field in cls.list_owners():
            if owner.link_column in differing:
                for owner_id in (stored[owner.link_column], differing[owner.link_column]):
                    if owner_id:
                        changed.add(owner, owner_id, [field.name])
        return changed

    @classmethod
    async def write_differing(
        cls, session: AsyncSession, stored: RowMapping, columns: dict, changed: Changes
    ) -> dict:
        """Write each of ``columns`` whose value differs from ``stored``, the row as the table
        holds it, set the timers of those columns, and add the row to ``changed``. Give the
        columns that differ. Druks writes nothing when none does."""
        table = cls.__table__
        row_id = stored["id"]
        differing = {
            name: value for name, value in columns.items() if cls.is_changed(value, stored[name])
        }
        if differing:
            await session.execute(update(table).where(table.c.id == row_id).values(differing))
            await cls.set_timers(session, row_id, differing)
            changed.add(cls.record, row_id, cls.list_changed_fields(differing, stored))
        return differing

    @staticmethod
    def is_changed(value, stored) -> bool:
        """Whether a write of ``value`` changes ``stored``, what a column of a row holds.
        Python compares two times by their instant, and an int with a float by its value. A
        row reads a file as a new ``File``, so a file is the same when its id is."""
        if type(value) is File:
            return not stored or value.id != stored.id
        if type(stored) is list:
            return (value or []) != stored
        return value != stored

    @classmethod
    def list_changed_fields(cls, columns: dict, stored: RowMapping | None = None) -> list[str]:
        """The names of the fields that a write of ``columns`` changes, for a person who reads
        the row: in the row ``stored``, or in a new row, whose fields were empty before."""
        return [
            field.name
            for field in cls.record.fields
            if field.get_type(cls.records).is_written(cls, columns, stored)
        ]

    @classmethod
    async def write_fields(
        cls, session: AsyncSession, row_id: int, fields: dict, *, failure: str
    ) -> Changes:
        """Write ``fields``, which a run gives, to the row with the id ``row_id``, as
        ``update_row`` says. A value that the row refuses fails the run, and the reason starts
        with ``failure``."""
        try:
            return await cls.update_row(session, row_id, fields)
        except RowRefusedError as error:
            raise FatalError(f"{failure} wrote no field: {error}") from error
        except IntegrityError as error:
            raise FatalError(
                f"{failure} wrote no field, because the {cls.record.get_label()} "
                f"refused the value: {error.orig}"
            ) from error

    @classmethod
    async def save_rows(
        cls,
        session: AsyncSession,
        row_id: int,
        field: spec.Field,
        rows: list[dict],
        *,
        original: list[dict],
        changed: Changes,
        failure: str,
    ) -> dict[str, int]:
        """Save ``rows``, which a step gives, as the rows that the row with the id ``row_id``
        lists in ``field``, and give how many rows each change touched, by the name of the
        change. Add each new or changed row and this row to ``changed``, and no other row
        that lists one of them.

        A row whose key this row lists already takes each value that the new row holds, and
        keeps each field that the new row leaves out. ``original`` holds the rows as the step
        read them. A row with a key that the step read takes only the values that differ from
        what the step read, so a step that gives a whole row back does not write back what it
        read of the other fields. A row with a new key is added, and each other row stays.
        Druks does not add a row again that the step read and that is gone. When the listed
        record has no key, ``rows`` replace the listed rows, unless they hold the same values
        in the same order. A field that an added row leaves out is empty. A row that lists
        rows itself saves them by the same rule, and a list that is null or left out changes
        no row. A kept row counts as updated when one of its values differs, or when a row
        that it lists changes.

        A key twice in ``rows``, and a row that the record refuses, fail the run, and the
        reason starts with ``failure``."""
        listed = cls.get_model(field.type)
        table = listed.__table__
        # A link to this record writes the same column, and the row belongs to the row that
        # lists it.
        belonging = {cls.record.link_column: row_id}
        key = listed.record.key_field and listed.record.key_field.name
        read_rows = {row[key]: row for row in original} if key else {}
        refused = f"{failure} saved no row of '{field.name}'"
        counts = {"removed": 0, "added": 0, "updated": 0}
        try:
            if key:
                keys = [row[key] for row in rows]
                twice = sorted({str(each) for each in keys if keys.count(each) > 1})
                if twice:
                    raise RowRefusedError(
                        f"the key '{twice[0]}' is in the answer more than once. Give each row a "
                        "key of its own."
                    )
            query = select(table).filter_by(**belonging).order_by(table.c.id)
            stored_rows = (await session.execute(query)).mappings().all()
            new_rows = []
            for row in rows:
                changes = row
                if key and row[key] in read_rows:
                    as_read = read_rows[row[key]]
                    # The step read the id of a linked row and gives its key, so a link
                    # always differs.
                    changes = {
                        name: value for name, value in row.items() if value != as_read.get(name)
                    }
                if approval := listed.find_approval(changes):
                    row_key = f" with the key '{row[key]}'" if key else ""
                    raise FatalError(
                        f"{failure} cannot save the row{row_key} in '{field.name}'. "
                        f"A step cannot write an approval to '{approval}'. "
                        "Leave out the field or give null to empty it."
                    )
                changes = await listed.check_values(session, changes)
                new_rows.append(await listed.get_columns(session, changes) | belonging)
            if key:
                by_key = {stored[key]: stored for stored in stored_rows}
                kept_rows = [by_key.get(row[key]) for row in rows]
            elif listed.holds_rows(stored_rows, new_rows):
                kept_rows = stored_rows
            else:
                kept_rows = [None] * len(rows)
                removed = await session.execute(delete(table).filter_by(**belonging))
                counts["removed"] = removed.rowcount
            for row, columns, stored in zip(rows, new_rows, kept_rows, strict=True):
                if stored:
                    listed_id = stored["id"]
                    await listed.write_differing(session, stored, columns, changed)
                elif key and row[key] in read_rows:
                    # Another run removed this row after the step read it.
                    continue
                else:
                    listed_id = await listed.insert_columns(session, columns)
                    changed.add(listed.record, listed_id, listed.list_changed_fields(columns))
                    counts["added"] += 1
                for each in listed.record.fields:
                    # An empty list is an answer: it removes the rows of a record with no key.
                    # ast-grep-ignore: rule-2
                    if each.lists_rows(cls.records) and row.get(each.name) is not None:
                        await listed.save_rows(
                            session,
                            listed_id,
                            each,
                            row[each.name],
                            original=[],
                            changed=changed,
                            failure=failure,
                        )
                if stored and (listed.record.name, listed_id) in changed:
                    counts["updated"] += 1
        except RowRefusedError as error:
            raise FatalError(f"{refused}: {error}") from error
        except IntegrityError as error:
            raise FatalError(
                f"{refused}, because the {listed.record.get_label()} refused the row: {error.orig}"
            ) from error
        if any(counts.values()):
            changed.add(cls.record, row_id, [field.name])
        return counts

    @classmethod
    def find_approval(cls, values: dict) -> str | None:
        """The name of an approval field that ``values`` fills. Only null can empty one."""
        for field in cls.record.list_fields_of("approval"):
            # Even an empty object is a value.
            # ast-grep-ignore: rule-2
            if values.get(field.name) is not None:
                return field.name

    @classmethod
    def holds_rows(cls, stored_rows: Sequence[RowMapping], new_rows: Sequence[dict]) -> bool:
        """Whether ``stored_rows`` hold the values of the columns ``new_rows``, in the same
        order."""
        # An insert leaves each column that the row does not give empty.
        names = [
            column.name for column in cls.__table__.c if column.name not in ("id", "created_at")
        ]
        return len(stored_rows) == len(new_rows) and not any(
            cls.is_changed(columns.get(name), stored[name])
            for stored, columns in zip(stored_rows, new_rows, strict=True)
            for name in names
        )

    @classmethod
    async def remove_rows(cls, session: AsyncSession, rows: Sequence[Self]) -> int:
        """Remove ``rows``, and give how many rows of the record went. Postgres deletes with
        them each row that they list, so the live runs of all those rows stop first. DBOS
        cancels a run at once, outside the transaction of ``session``, so a run stays
        cancelled when the delete fails."""
        removed = [(cls, rows)]
        # Each row that Postgres deletes can list rows of its own.
        for model, owner_rows in removed:
            for field in model.record.fields:
                if field.lists_rows(cls.records):
                    listed = cls.get_model(field.type)
                    owner_link = listed.__table__.c[model.record.link_column]
                    query = select(listed).where(owner_link.in_([row.id for row in owner_rows]))
                    if listed_rows := (await session.scalars(query)).all():
                        removed.append((listed, listed_rows))
        failure = f"The {cls.record.get_label()} was removed."
        for model, removed_rows in removed:
            for workflow in cls.get_app().workflows.all():
                if workflow.subject is model:
                    for row in removed_rows:
                        await workflow.cancel(row, failure=failure)
        table = cls.__table__
        result = await session.execute(
            delete(table).where(table.c.id.in_([row.id for row in rows]))
        )
        return result.rowcount

    @classmethod
    async def set_timers(cls, session: AsyncSession, row_id: int, columns: dict) -> None:
        """Set the timer of each workflow on the record whose ``onSchedule`` names a ``time``
        field of ``columns``, which Druks wrote to the row with the id ``row_id`` in the
        transaction of ``session``."""
        for workflow in cls.get_app().manifest.workflows:
            # A write gives only the columns that it changes.
            if workflow.record == cls.record.name and workflow.runs.time_field in columns:
                await cls.set_timer(session, workflow, row_id)

    @classmethod
    async def set_held_timers(cls, session: AsyncSession, workflow: spec.AppWorkflow) -> int:
        """Set the timer of ``workflow`` on each row that holds a time ahead in the ``time``
        field that its ``onSchedule`` names, and give how many rows hold one."""
        table = cls.__table__
        time = table.c[workflow.runs.time_field]
        now = datetime.datetime.now(datetime.UTC)
        row_ids = (await session.scalars(select(table.c.id).where(time > now))).all()
        for row_id in row_ids:
            await cls.set_timer(session, workflow, row_id)
        return len(row_ids)

    @classmethod
    async def set_timer(
        cls, session: AsyncSession, workflow: spec.AppWorkflow, row_id: int
    ) -> None:
        """Set the timer of ``workflow`` when the row with the id ``row_id`` holds a time in
        the future in the ``time`` field that ``onSchedule`` names.

        The timer enters the queue in the transaction of ``session``, so a write that rolls
        back sets no timer. At the time, it runs the step ``schedule.time`` of its workflow,
        as the account that wrote the time, or with no account at the start of Druks, as
        ``workflow_body.set_held_timers`` says. Its id is the workflow, the row and the instant,
        so the same time written twice sets one timer, which keeps the account that first
        wrote it. A time in the past sets no timer."""
        table = cls.__table__
        now = datetime.datetime.now(datetime.UTC)
        # Postgres keeps a time with no time zone in its own time zone. The timer compares its
        # time with the row, so it takes the time that the row holds.
        held = table.c[workflow.runs.time_field]
        time = await session.scalar(select(held).where(table.c.id == row_id))
        if time and time > now:
            instant = time.astimezone(datetime.UTC)
            kind = f"{cls.get_app().name}.{workflow.name}"
            options: EnqueueOptions = {
                "workflow_name": constants.TIMER_WORKFLOW,
                "queue_name": TASK_QUEUE,
                "workflow_id": f"{constants.TIMER_WORKFLOW}:{kind}:{row_id}:{instant.isoformat()}",
                "delay_seconds": (instant - now).total_seconds(),
            }
            await enqueue_in_transaction(
                session, options, kind, row_id, instant.isoformat(), current_account_id.get()
            )
