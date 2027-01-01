import datetime
import sys
from collections.abc import Sequence
from decimal import Decimal
from typing import ClassVar, Self

from sqlalchemy import (
    ColumnElement,
    ForeignKey,
    FromClause,
    Numeric,
    Select,
    Subquery,
    Text,
    case,
    cast,
    func,
    inspect,
    null,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import MultipleResultsFound, NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column
from sqlalchemy.types import TypeDecorator

from druks.accounts.models import Account
from druks.core.utils.time import ensure_utc
from druks.exceptions import ValidationError
from druks.files import File
from druks.files.models import FileRecord
from druks.models import Base, StoredSubject
from druks.prompts.resolver import get_template_from_text
from druks.services import Connection

from . import constants, spec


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

    def process_bind_param(
        self, value: list[datetime.datetime | None] | None, dialect: object
    ) -> list:
        return [
            time and ensure_utc(time).astimezone(datetime.UTC).isoformat() for time in value or []
        ]

    def process_result_value(self, value: list[str | None], dialect: object) -> list:
        return [time and datetime.datetime.fromisoformat(time) for time in value]


def get_time_text(
    when: datetime.datetime,
    zone: datetime.tzinfo,
    day: datetime.date | None = None,
    *,
    inline: bool = False,
) -> str:
    """A date inside generated text, such as a title, a group or a list of times."""
    local = when.astimezone(zone)
    today = datetime.datetime.now(zone).date()
    clock = local.strftime("%H:%M")
    if day == local.date() and clock != "00:00":
        return clock
    relative = {-1: "Yesterday", 0: "Today", 1: "Tomorrow"}.get((local.date() - today).days)
    if relative:
        label = relative.lower() if inline else relative
    else:
        label = local.strftime("%a %-d %b" if local.year == today.year else "%a %-d %b %Y")
    return label if clock == "00:00" else f"{label}, {clock}"


async def get_rendered_text(template: str, **context: dict) -> str:
    """The text that ``template`` gives from the fields in ``context``. A template that
    fails gives an empty text."""
    try:
        parts = []
        async for part in get_template_from_text(template).generate_async(**context):
            # A missing slot would leave its surrounding words on their own.
            if not part:
                return ""
            parts.append(part)
        return "".join(parts).strip()
    except constants.TEMPLATE_ERRORS:
        # A number over no rows is empty, and a template that divides by it fails.
        return ""


class RecordRow:
    """What the table class of a record of an App file adds to its base: the record, the
    reads of its rows, and the SQL of a list, a calendar, a chart and a counted field."""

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
            return f"Untitled {record.get_singular()}"
        value = self.read_value(field.name)
        if field.title and not (value and value.strip()):
            return record.missing_title()
        if field.key:
            return get_time_text(value, zone) if field.type == "time" else self.key_text()
        if field.type == "time":
            return f"{record.get_label()} of {get_time_text(value, zone, inline=True)}"
        return spec.choice_label(value) if field.choices else value

    @classmethod
    def get_model(cls, name: str) -> type[Self]:
        """The table class of the record ``name`` of the same App file."""
        return getattr(sys.modules[cls.__module__], name)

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
        for owner in self.records.values():
            if owner.find_list_of(self.record) and (owner_id := getattr(self, owner.link_column)):
                return await self.session.get(self.get_model(owner.name), owner_id)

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
                if not (field.many and field.type in self.records):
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
            if group.type in cls.records:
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
        first_time = next(
            (
                field.name
                for field in cls.record.stored_fields
                if field.type == "time" and not field.many
            ),
            "",
        )
        for name in table.sort or ([first_time] if first_time else []):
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
        first, dot, last = calendar.time.partition(".")
        if dot:
            listed = cls.get_model(cls.record.fields_by_name[first].type)
            rows = listed.get_visible_rows(account)
            link = rows.c[cls.record.link_column]
            value = rows.c[last]
            return (
                select(row, value.label("moment"), aliased(listed, rows))
                .outerjoin(rows, (link == visible.c.id) & value.is_not(None))
                .order_by(value, visible.c.id, rows.c.id)
            )
        value = visible.c[first]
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
        elif spec.holds_a_sign_in(cls.record, cls.records):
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
                f"'{name}' does not name exactly one {cls.record.get_label().lower()}. Check the "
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
            elif fields[name].type in cls.records:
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
