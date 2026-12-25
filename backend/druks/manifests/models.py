import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar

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
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, aliased, mapped_column
from sqlalchemy.types import TypeDecorator

from druks.accounts.models import Account
from druks.core.utils.time import ensure_utc
from druks.models import Base, StoredSubject
from druks.services import Connection
from druks.settings import get_settings

from . import spec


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
    position: Mapped[Any] = mapped_column(JSONB(none_as_null=True), nullable=True)
    run_id: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)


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


class Times(TypeDecorator):
    """The column of a ``many`` field of the type ``time``. Postgres keeps the list as
    JSON, which holds each time as its text in UTC, and Python reads each text back as a
    time. So the list that Druks writes equals the list that it reads."""

    impl = JSONB
    cache_ok = True

    def process_bind_param(self, value: list[datetime] | None, dialect: object) -> list | None:
        return value and [ensure_utc(time).astimezone(UTC).isoformat() for time in value]

    def process_result_value(self, value: list[str] | None, dialect: object) -> list | None:
        return value and [datetime.fromisoformat(time) for time in value]


class RecordRows:
    """What the table class of a record of an App file adds to its base: the record,
    and the SQL of a list, a calendar, a chart and a counted field."""

    record: ClassVar[spec.Record]
    records: ClassVar[dict[str, spec.Record]]

    @staticmethod
    def get_local_timezone(account: Account | None) -> str:
        """The timezone in which a list reads the day of a time: the timezone of
        ``account``, or of the installation for a caller with no account."""
        if account:
            return account.local_timezone
        return get_settings().timezone

    @classmethod
    def select_list_rows(
        cls,
        account: Account | None,
        work: Subquery,
        table: spec.Table,
        owner: StoredSubject | None = None,
    ) -> Select:
        """The first ``BOARD_LIMIT`` rows of the record that ``account`` sees, in the
        order of ``table``: the ``table`` view of the record, or of a view of the app.
        The rows of one group come together: the groups of a field with choices in the
        order of the choices, the days of a time oldest first, or newest first when
        ``sort`` starts with that time and ``-``, and the groups of a link in the order
        of the titles of the linked rows that ``account`` sees. A row with no value
        comes last. Inside a group, ``sort`` gives the order. With no ``sort``, the
        questions for the caller in ``work`` come first, then the failures, then the
        other rows, each in the order of the board. The rows of a record with no page
        have no work and no board, and they follow their ids. A tab shows only the
        rows that ``owner`` lists. It keeps id order inside each group unless the
        table gives a sort order.

        The page puts the rows of ``group: status`` in their groups, because a row can
        take its state from a row that it lists. Here the questions for the caller come
        first, longest wait first, and then the failures, also with ``sort``, so that
        the limit keeps them."""
        has_board_order = not owner and issubclass(cls, StoredSubject)
        rows = cls.__table__ if has_board_order else cls.select_visible_rows(account, owner)
        fields = cls.record.fields_by_name
        priority = case((work.c.needs_answer, 0), (work.c.run_id.is_not(None), 1), else_=2)
        is_by_status = table.group == "status"
        order = []
        joins = []
        if is_by_status:
            asked_at = case((work.c.needs_answer, work.c.input_requested_at))
            order.extend([priority, asked_at])
            joins.append((work, work.c.subject_id == cast(rows.c.id, Text)))
        elif table.group:
            group = fields[table.group]
            column = rows.c[group.name]
            if group.type in cls.records:
                linked = getattr(sys.modules[cls.__module__], group.type)
                linked_rows = linked.select_visible_rows(account)
                title = cast(linked_rows.c[linked.record.key_field.name], Text)
                if title_field := linked.record.title_field:
                    title = func.coalesce(func.nullif(linked_rows.c[title_field.name], ""), title)
                order.extend([title.nulls_last(), linked_rows.c.id.nulls_last()])
                joins.append((linked_rows, linked_rows.c.id == column))
            elif group.choices:
                positions = {choice: index for index, choice in enumerate(group.choices)}
                order.append(case(positions, value=column).nulls_last())
            else:
                day = func.date(func.timezone(cls.get_local_timezone(account), column))
                if table.sort and table.sort[0] == f"-{group.name}":
                    day = day.desc()
                order.append(day.nulls_last())
        for name in table.sort:
            field = fields[name.removeprefix("-")]
            value = cls.get_field_value(field, rows, account)
            if name.startswith("-"):
                value = value.desc()
            order.append(value.nulls_last())

        if not has_board_order:
            statement = select(aliased(cls, rows)).order_by(*order, rows.c.id)
        elif table.sort:
            statement = cls.select_board_rows(account).order_by(None).order_by(*order, cls.id)
        elif is_by_status:
            statement = cls.select_board_rows(account, *order)
        else:
            statement = cls.select_board_rows(account, *order, priority)
            joins.append((work, work.c.subject_id == cast(cls.id, Text)))
        for target, condition in joins:
            statement = statement.outerjoin(target, condition)
        return statement

    @classmethod
    def select_calendar_rows(
        cls,
        account: Account | None,
        work: Subquery,
        start: datetime,
        end: datetime | None,
        calendar: spec.Calendar,
        owner: StoredSubject | None = None,
    ) -> Select:
        """Each row that ``account`` sees with each different time that ``calendar``
        gives it from ``start``, soonest first, and whether the row needs an answer from
        ``account``. With ``end``, only the times before it. A tab shows only the rows
        that ``owner`` lists. A path reads only the listed rows that ``account`` sees."""
        visible = cls.select_visible_rows(account, owner)
        row = aliased(cls, visible)
        first, dot, last = calendar.time.partition(".")
        if dot:
            field = cls.record.fields_by_name[first]
            listed = getattr(sys.modules[cls.__module__], field.type)
            rows = listed.select_visible_rows(account)
            link = rows.c[cls.record.link_column]
            value = rows.c[last]
            times = select(link.label("owner"), value.label("moment")).distinct().subquery()
            value = times.c.moment
            statement = select(row, value).join(times, times.c.owner == visible.c.id)
        else:
            value = visible.c[first]
            statement = select(row, value)
        statement = statement.where(value >= start)
        if end:
            statement = statement.where(value < end)
        return (
            statement.outerjoin(work, work.c.subject_id == cast(visible.c.id, Text))
            .add_columns(work.c.needs_answer)
            .order_by(value, visible.c.id)
        )

    @classmethod
    def select_visible_rows(
        cls, account: Account | None, owner: StoredSubject | None = None
    ) -> Subquery:
        """The rows that ``account`` sees, limited to those that ``owner`` lists when
        given. A record can count its own rows, so each read needs its own name."""
        rows = select(cls.__table__)
        if owner:
            rows = rows.where(cls.__table__.c[owner.record.link_column] == owner.id)
        if issubclass(cls, StoredSubject):
            rows = rows.where(cls.is_visible_to(account))
        elif spec.holds_a_sign_in(cls.record, cls.records):
            # A record without a page is not a subject. Its sign-in names the owner.
            key = cls.__table__.c[cls.record.key_field.name]
            rows = rows.where(Connection.is_owned_by(key, account))
        return rows.subquery()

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
        owner = None
        # A table has no truth value.
        # ast-grep-ignore: rule-2
        if row is not None:
            owner = cls.record
        path, value = field.get_count_path(owner, cls.records)
        module = sys.modules[cls.__module__]
        first, *listed = path
        model = getattr(module, first.name)
        target = model.select_visible_rows(account)
        rows = target
        conditions = []
        if field.path.partition(".")[0] not in cls.records:
            # The path starts at a list of the row.
            conditions.append(target.c[owner.link_column] == row.c.id)
        for record in listed:
            link = model.record.link_column
            model = getattr(module, record.name)
            child = model.select_visible_rows(account)
            rows = rows.join(child, child.c[link] == target.c.id)
            target = child
        if field.days:
            conditions.append(target.c.created_at >= func.now() - timedelta(days=field.days))
        fields = {each.name: each for each in model.record.fields}
        for name in field.where:
            column = model.get_field_value(fields[name], target, account)
            expected = field.get_where_value(name, owner)
            if type(expected) is spec.Field and expected.many:
                # The rows that the row of the outer query lists.
                listed_rows = getattr(module, expected.type).select_visible_rows(account)
                ids = select(listed_rows.c.id).where(listed_rows.c[owner.link_column] == row.c.id)
                conditions.append(column.in_(ids.correlate(row)))
            elif type(expected) is spec.Field:
                conditions.append(column == cls.get_field_value(expected, row, account))
            elif fields[name].type in cls.records:
                # A link holds the id of a row, and the file names the row by its key.
                linked = getattr(module, fields[name].type)
                linked_rows = linked.select_visible_rows(account)
                key = linked_rows.c[linked.record.key_field.name]
                conditions.append(column.in_(select(linked_rows.c.id).where(key == expected)))
            else:
                conditions.append(column == expected)
        if not value:
            number = func.count()
        else:
            column = model.get_field_value(value, target, account)
            if field.count:
                number = func.count(column.distinct())
            elif field.median:
                number = cast(func.percentile_cont(0.5).within_group(column), Number)
            elif field.sum:
                number = cast(func.sum(column), Number)
            else:
                number = func.max(column)
        # The number reads the row of the outer query, and no other table of it.
        return select(number).select_from(rows).where(*conditions).correlate(row)
