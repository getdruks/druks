from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, Numeric, inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from druks.core.utils.time import ensure_utc
from druks.models import Base


def read_value(model, name: str, row):
    """The value of the field ``name`` of ``row``. Python knows a column by another name
    than the field, as ``loader.declare_records`` says."""
    return getattr(row, inspect(model).get_property_by_column(model.__table__.c[name]).key)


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
