from datetime import datetime

from sqlalchemy import ColumnElement, String
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column
from uuid_utils import uuid7


def uuid7_str() -> str:
    return str(uuid7())


class Uuid7Pk:
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uuid7_str)


class SoftDelete:
    """A row that a delete marks and keeps. A row is active until a delete marks it."""

    deleted_at: Mapped[datetime | None] = mapped_column(default=None)

    @hybrid_property
    def is_active(self) -> bool:
        return not self.deleted_at

    @is_active.inplace.expression
    @classmethod
    def _is_active(cls) -> ColumnElement[bool]:
        return cls.deleted_at.is_(None)
