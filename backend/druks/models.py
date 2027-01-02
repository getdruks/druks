import enum
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self

import sqlalchemy
from pydantic import TypeAdapter
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncAttrs, AsyncSession, async_object_session
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from druks.core.utils.time import ensure_utc
from druks.exceptions import DetachedRowError, ObjectNotFound
from druks.registry import _SubjectApp, find_declaring_app, get_app_by_module

if TYPE_CHECKING:
    from druks.accounts.models import Account
    from druks.durable.datastructures import Subject
    from druks.durable.schemas import SubjectStatus, SubjectSummary
    from druks.workflows import Workflow

BOARD_LIMIT = 100

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def snake_name(name: str) -> str:
    # "ProjectRepo" → "project_repo": the durable identity a class spells itself.
    return _CAMEL_BOUNDARY.sub("_", name).lower()


# A StrEnum or Literal column stores its value as text under a CHECK of the allowed
# values, so the database refuses what the Python type refuses.
_CHOICES = sqlalchemy.Enum(
    enum.StrEnum,
    native_enum=False,
    create_constraint=True,
    length=64,
    values_callable=lambda members: [member.value for member in members],
)


class _UtcDateTime(TypeDecorator):
    impl = sqlalchemy.DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return ensure_utc(value) if value else value


class Number(TypeDecorator):
    """The column of a ``number`` field. It gives a whole number as an int and each
    other number as a float, so 12 stays 12 and 1.5 stays 1.5."""

    impl = sqlalchemy.Numeric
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


class Base(AsyncAttrs, DeclarativeBase):
    # A model declares the Python type and no column type: datetimes are tz-aware
    # UTC, a StrEnum or Literal is checked text, and list and dict are JSONB.
    type_annotation_map = {
        datetime: _UtcDateTime(),
        enum.StrEnum: _CHOICES,
        Literal: _CHOICES,
        list: JSONB,
        dict: JSONB,
    }

    @property
    def session(self) -> AsyncSession:
        """The session this row is loaded in; a mutation writes through it."""
        if session := async_object_session(self):
            return session
        raise DetachedRowError(type(self).__name__)

    @staticmethod
    def utc_now() -> datetime:
        return datetime.now(UTC).replace(microsecond=0)


class Model(Base):
    """A table an app keeps. Druks names the table for the app and the class, and a
    row reads and writes through the session of the request or step it runs in."""

    __abstract__ = True

    # The order ``filter`` and a subject's board read rows in, as the class declared
    # it: ``class Report(Model, ordering=("-created_at",))`` is newest first.
    _ordering: ClassVar[tuple[str, ...]] = ()

    def __init_subclass__(cls, ordering: tuple[str, ...] = (), **kwargs: Any) -> None:
        if ordering:
            cls._ordering = ordering
        # A table is named for its app and its class unless the class names it.
        if "__tablename__" not in cls.__dict__ and not cls.__dict__.get("__abstract__"):
            app = find_declaring_app(cls.__module__).name
            cls.__tablename__ = f"{app}_{snake_name(cls.__name__)}"
        super().__init_subclass__(**kwargs)

    @classmethod
    async def create(cls, **fields: object) -> Self:
        """A saved row, flushed so it carries its id."""
        # Cycle: the session seam is built on this module's Base.
        from druks.db import db_session

        row = cls(**fields)
        db_session().add(row)
        await db_session().flush()
        return row

    async def save(self) -> None:
        await self.session.flush()

    async def delete(self) -> None:
        await self.session.delete(self)
        await self.session.flush()

    @classmethod
    async def get(cls, session: AsyncSession | None = None, **fields: object) -> Self:
        """The one row whose fields hold these values. A miss raises ``ObjectNotFound``,
        which a route answers with 404 and a page with an empty state. Platform code
        passes its session, and an app leaves it out."""
        if row := await cls.get_or_none(session, **fields):
            return row
        raise ObjectNotFound(snake_name(cls.__name__).replace("_", " "), fields)

    @classmethod
    async def get_or_none(
        cls, session: AsyncSession | None = None, **fields: object
    ) -> Self | None:
        """The one row whose fields hold these values, or None. Two rows raise
        SQLAlchemy's ``MultipleResultsFound``."""
        from druks.db import db_session

        return (await (session or db_session()).scalars(cls._select_matching(fields))).one_or_none()

    @classmethod
    async def all(cls) -> list[Self]:
        """Every row, in the class's ordering, or in primary key order when it
        declares none."""
        return await cls._list_matching({})

    @classmethod
    async def filter(cls, **fields: object) -> list[Self]:
        """The rows whose fields hold these values, ordered like ``all()``."""
        if fields:
            return await cls._list_matching(fields)
        raise TypeError(
            f"{cls.__name__}.filter() needs a field to match. "
            f"Call {cls.__name__}.all() to read every row."
        )

    @classmethod
    async def _list_matching(cls, fields: dict[str, object]) -> list[Self]:
        from druks.db import db_session

        ordering = cls._get_order_by() or cls.__mapper__.primary_key
        statement = cls._select_matching(fields).order_by(*ordering)
        return list(await db_session().scalars(statement))

    @classmethod
    def _get_order_by(cls) -> list[str | sqlalchemy.UnaryExpression[object]]:
        # Django's form: a leading "-" sorts that column descending.
        return [
            sqlalchemy.desc(name.removeprefix("-")) if name.startswith("-") else name
            for name in cls._ordering
        ]

    @classmethod
    def _select_matching(cls, fields: dict[str, object]) -> sqlalchemy.Select[tuple[Self]]:
        # Ids arrive as text off a URL or an event, so a text value is read as its
        # column's type, and one the column could never hold matches no row.
        values = dict(fields)
        for name, value in fields.items():
            if type(value) is str and name in cls.__table__.columns:
                column_type = cls.__table__.columns[name].type.python_type
                try:
                    values[name] = TypeAdapter(column_type).validate_python(value)
                except ValueError:
                    return sqlalchemy.select(cls).where(sqlalchemy.false())
        return sqlalchemy.select(cls).filter_by(**values)


class StoredSubject(Model):
    """A row an app's runs are about — a work item, a repo, a document.
    Subclass it instead of ``Model``: the class name is the subject type, so
    ``WorkItem`` is ``work_item``, unless the class body sets ``subject_type``. The app
    that defines the class is part of what identifies a row, so two apps can each
    define a ``WorkItem``."""

    __abstract__ = True

    subject_type: ClassVar[str]
    subject_app = _SubjectApp()
    # The account that a row belongs to, as a mapped attribute, when each row belongs to
    # one person. The board then lists only the rows of the caller.
    owner_id = None

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        if "subject_type" not in cls.__dict__:
            cls.subject_type = snake_name(cls.__name__)
        super().__init_subclass__(**kwargs)

    @property
    def identity(self) -> dict[str, Any]:
        """What a run or an event records in place of the row, which can be gone by
        the time either is read."""
        if self.id:
            return {"app": self.subject_app, "type": self.subject_type, "id": self.id}
        raise ValueError(f"unsaved {type(self).__name__} has no identity — flush it first")

    def __str__(self) -> str:
        """How the subject shows itself on runs, events, the Activity feed, and its
        board. Its type and id identify it, so the name need not be unique."""
        return f"{self.subject_type.replace('_', ' ')} {self.id}"

    @property
    def key(self) -> str:
        return str(self)

    async def announce(self, topic: str, **facts: Any) -> None:
        """Record and deliver a domain fact. The event and every subscriber's writes
        commit together, or none does."""
        # The event log is built on this module's Base.
        from druks.db import atomic, db_session
        from druks.events.models import Event

        async with atomic():
            await Event.announce(db_session(), self, topic, facts)

    def get_summary(self) -> "SubjectSummary":
        """The header the platform's own screens show. An app with its own frontend
        overrides it to add the fields that frontend reads."""
        # Cycle: the durable read side is built on this module's Base.
        from druks.durable.schemas import SubjectSummary

        return SubjectSummary.model_validate(self)

    @classmethod
    async def list_summaries(cls, account: "Account | None") -> "Sequence[SubjectSummary]":
        """The rows of ``list_for_account``, each as its summary. Override to select
        differently."""
        return [row.get_summary() for row in await cls.list_for_account(account)]

    @classmethod
    async def list_for_account(cls, account: "Account | None") -> list[Self]:
        """The rows on this class's board, in the class's ordering or newest movement
        first. ``account`` is the caller, or None when there is no caller. A class with an
        ``owner_id`` lists only the rows of the caller, and each other class shares its
        board."""
        from druks.db import db_session

        return list(await db_session().scalars(cls.select_board_rows(account)))

    @classmethod
    def select_board_rows(
        cls, account: "Account | None", *priority: sqlalchemy.ColumnElement
    ) -> sqlalchemy.Select:
        """The first ``BOARD_LIMIT`` visible rows, in board order within each priority
        group."""
        ordering = cls._get_order_by() or [cls.updated_at.desc(), cls.id.desc()]
        # ``BOARD_LIMIT`` rows cover a board. A bigger one selects for itself.
        return (
            sqlalchemy.select(cls)
            .where(cls.is_visible_to(account))
            .order_by(*priority, *ordering)
            .limit(BOARD_LIMIT)
        )

    @hybrid_method
    def is_visible_to(self, account: "Account | None") -> bool:
        """Whether ``account`` sees this row. On the class, it is the same rule as a SQL
        condition. A class with no ``owner_id`` shows each row to every account. A class
        with one shows a row only to its owner, and a row with an empty owner only to a
        caller with no account."""
        # A SQL expression has no truth value.
        # ast-grep-ignore: rule-2
        return type(self).owner_id is None or self.owner_id == (account and account.id)

    @is_visible_to.inplace.expression
    @classmethod
    def _is_visible_to(cls, account: "Account | None") -> sqlalchemy.ColumnElement[bool]:
        # A SQL expression has no truth value.
        # ast-grep-ignore: rule-2
        if cls.owner_id is not None:
            return cls.owner_id == (account and account.id)
        return sqlalchemy.true()

    @classmethod
    def is_owned_by(
        cls, subject_id: sqlalchemy.ColumnElement[str], account: "Account | None"
    ) -> sqlalchemy.ColumnElement[bool]:
        """Whether ``subject_id`` names a row of ``account`` in a class with an ``owner_id``."""
        return subject_id.in_(
            sqlalchemy.select(sqlalchemy.cast(cls.id, sqlalchemy.Text)).where(
                cls.is_visible_to(account)
            )
        )

    async def list_related_subjects(
        self, account: "Account | None"
    ) -> "Sequence[Subject | StoredSubject]":
        """The other subjects that ``account`` sees and whose facts ``SubjectActivity``
        shows with the facts of this row. A row has none by default."""
        return []

    @classmethod
    def _list_app_workflows(cls) -> "list[type[Workflow]]":
        """The workflows of the app this class belongs to. Its reads count their runs,
        so another app's run on the same subject does not show."""
        return get_app_by_module(cls.__module__).workflows.all()

    async def get_status(self, *, workflow: "type[Workflow] | None" = None) -> "SubjectStatus":
        from druks.accounts.models import Account
        from druks.db import db_session
        from druks.durable.reads import get_subject_status

        if workflow:
            workflows = [workflow]
        else:
            workflows = self._list_app_workflows()
        session = db_session()
        return await get_subject_status(
            session,
            self.subject_app,
            self.subject_type,
            str(self.id),
            workflows=workflows,
            account=await Account.get_current(session),
        )

    @classmethod
    async def get_statuses(cls, subject_ids: Sequence[str | int]) -> "dict[str, SubjectStatus]":
        """Where a whole board stands, keyed by subject id — one read for the whole
        board, so a page listing rows does not ask once per row."""
        from druks.accounts.models import Account
        from druks.db import db_session
        from druks.durable.reads import get_subject_statuses

        session = db_session()
        return await get_subject_statuses(
            session,
            cls.subject_app,
            cls.subject_type,
            [str(subject_id) for subject_id in subject_ids],
            workflows=cls._list_app_workflows(),
            account=await Account.get_current(session),
        )

    @classmethod
    async def list_open(
        cls, *, limit: int = 50, workflows: "Sequence[type[Workflow]] | None" = None
    ) -> list[Self]:
        """The rows whose status is still open — still going, or failed and
        wanting the operator. It counts the runs of its app's workflows, or of
        ``workflows`` when given. What an app's active view lists."""
        # Cycle: the durable read side is built on this module's Base.
        from druks.catalog import Catalog
        from druks.db import db_session
        from druks.durable.models import Run

        # An empty list counts no runs, so only None means the class's own app.
        if workflows is None:  # ast-grep-ignore: rule-2
            workflows = cls._list_app_workflows()
        # The durable layer keys subjects by string, so the open ids come back as
        # text and cast to this table's integer key.
        open_ids = Run.open_subject_ids(
            cls.subject_app,
            cls.subject_type,
            await Catalog.current(db_session()),
            workflows=workflows,
        ).subquery()
        stmt = (
            sqlalchemy.select(cls)
            .where(
                cls.id.in_(
                    sqlalchemy.select(sqlalchemy.cast(open_ids.c.subject_id, sqlalchemy.Integer))
                )
            )
            .order_by(cls.id.desc())
            .limit(limit)
        )
        return list(await db_session().scalars(stmt))
