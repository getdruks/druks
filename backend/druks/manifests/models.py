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
    cast,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from druks.accounts.models import Account
from druks.core.utils.time import ensure_utc
from druks.models import Base, StoredSubject
from druks.services import Connection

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
    and the SQL of a counted field."""

    record: ClassVar[spec.Record]
    records: ClassVar[dict[str, spec.Record]]

    @classmethod
    def select_visible_rows(cls, account: Account | None) -> Subquery:
        """The rows of the record that ``account`` sees, under a name of their own. A
        record can count its own rows, so each read of the table needs its own name."""
        rows = select(cls.__table__)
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
