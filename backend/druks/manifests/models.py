import datetime
import sys
from collections.abc import Iterable, Sequence
from typing import ClassVar, Self

import sqlalchemy
from dbos import EnqueueOptions
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError, MultipleResultsFound, NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column

from druks import registry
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
from druks.models import Base, Number, StoredSubject
from druks.services import Connection

from . import constants, spec
from .datastructures import Changes
from .exceptions import RowNotFoundError, RowRefusedError
from .field_types import check_granted_accounts


class WatcherPosition(Base):
    """Where a Watcher file stopped for one vault row: a sign-in that it polls, or the
    card of the service that it polls."""

    __tablename__ = "watcher_positions"

    name: Mapped[str] = mapped_column(primary_key=True)
    secret_id: Mapped[str] = mapped_column(
        sqlalchemy.ForeignKey("vault.id", ondelete="CASCADE"), primary_key=True
    )
    # The call or the poll of the file decides what a position is. Druks only gives it back.
    position = mapped_column(JSONB(none_as_null=True), nullable=True)
    # A run writes only over the position that it read, and this names the run that wrote it.
    run_id: Mapped[str]
    updated_at: Mapped[datetime.datetime] = mapped_column(
        default=Base.utc_now, onupdate=Base.utc_now
    )


class RecordRow:
    """The mixin of the table class of each record of an App file. A value that a row cannot
    take raises ``RowRefusedError``."""

    record: ClassVar[spec.Record]
    records: ClassVar[dict[str, spec.Record]]

    def __str__(self) -> str:
        return self.get_title(datetime.UTC)

    def key_text(self) -> str:
        key = self.record.key_field
        return str(self.read_value(key.name))

    def title_source(self) -> spec.Field | None:
        if field := self.record.naming_field:
            return field
        fallbacks = [field for field in self.record.stored_fields if not field.is_hidden]
        for field in fallbacks:
            if field.many or field.is_status:
                continue
            field_type = field.get_type(self.records)
            if field_type.is_prose and not field_type.is_document:
                text = self.read_value(field.name)
                if text and text.strip() and len(text.splitlines()) == 1:
                    return field
        for field in fallbacks:
            if field.holds_one("time") and self.read_value(field.name):
                return field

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
        return getattr(sys.modules[f"{app.package}.manifest"], name)

    @classmethod
    def get_model(cls, name: str) -> type[Self]:
        return getattr(sys.modules[cls.__module__], name)

    @classmethod
    def get_app(cls) -> type[App]:
        return registry.get_app_by_module(cls.__module__)

    @classmethod
    def list_owners(cls) -> list[tuple[spec.Record, spec.Field]]:
        return [
            (owner, field)
            for owner in cls.records.values()
            if (field := owner.find_list_of(cls.record))
        ]

    @classmethod
    def has_page(cls) -> bool:
        # The loader makes only a record with a page a subject.
        return issubclass(cls, StoredSubject)

    def read_value(self, name: str):
        # The attribute of a column is ``value_<position>``. Only the table knows the column
        # by the name of the field, so Druks reaches each column through the table.
        column = self.__table__.c[name]
        return getattr(self, sqlalchemy.inspect(type(self)).get_property_by_column(column).key)

    async def get_owner(self) -> Self | None:
        for owner, _ in self.list_owners():
            if owner_id := getattr(self, owner.link_column):
                return await self.session.get(self.get_model(owner.name), owner_id)

    def get_owner_changes(self) -> Changes:
        changed = Changes()
        for owner, field in self.list_owners():
            if owner_id := getattr(self, owner.link_column):
                changed.add(owner, owner_id, [field.name])
        return changed

    async def list_related_subjects(self, account: Account | None) -> list[StoredSubject]:
        """The rows with a page that ``account`` sees above and below this row in the lists of
        the App file, at any depth. A row beside it, in the same list, is not one of them."""
        related = []
        row = self
        while row := await row.get_owner():
            if row.has_page() and row.is_visible_to(account):
                related.append(row)
        return related + await self.list_descendants(account)

    async def list_descendants(self, account: Account | None) -> list[StoredSubject]:
        related = []
        lists = [(self.record, [self.id])]
        while lists:
            owner, ids = lists.pop()
            for field in owner.fields:
                if not field.lists_rows(self.records):
                    continue
                listed = self.get_model(field.type)
                link = listed.__table__.c[owner.link_column]
                query = sqlalchemy.select(listed).where(link.in_(ids)).order_by(listed.id)
                below = (await self.session.scalars(query)).all()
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
        numbers = {row_id: {} for row_id in ids}
        if fields and ids:
            table = cls.__table__
            columns = [cls.get_field_value(field, table, account) for field in fields]
            statement = sqlalchemy.select(table.c.id, *columns).where(table.c.id.in_(ids))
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
        """What a template reads as ``record.<name>`` for each of ``rows``, by the id of the
        row."""
        values = await cls.get_counted_numbers(session, counted, [row.id for row in rows], account)
        for row in rows:
            for field in cls.record.stored_fields:
                if field.holds_one_plain_value:
                    values[row.id][field.name] = row.read_value(field.name)
        return values

    @classmethod
    async def get_pictures(cls, session: AsyncSession, rows: Sequence[Self]) -> dict[int, File]:
        pictures = {}
        if image := cls.record.image_field:
            pictures = {row.id: file for row in rows if (file := row.read_value(image.name))}
        deleted = await FileRecord.list_deleted_ids(
            session, [file.id for file in pictures.values()]
        )
        return {row_id: file for row_id, file in pictures.items() if file.id not in deleted}

    @classmethod
    def select_calendar_rows(
        cls,
        account: Account | None,
        calendar: spec.Calendar,
        owner: StoredSubject | None = None,
    ) -> sqlalchemy.Select:
        """One result for each row and moment: the row, the moment, and the listed row that
        holds the moment, if one does. A row with no moment gives one result, with None."""
        visible = cls.select_visible_rows(account, owner)
        row = aliased(cls, visible)
        holder, listed_field = cls.record.find_listed_field(calendar.time, cls.records)
        if holder:
            rows = cls.get_model(holder.type).select_visible_rows(account)
            link = rows.c[cls.record.link_column]
            value = rows.c[listed_field.name]
            return (
                sqlalchemy.select(
                    row, value.label("moment"), aliased(cls.get_model(holder.type), rows)
                )
                # The left join keeps a row with no dated listed row, for the undated rows.
                .outerjoin(rows, (link == visible.c.id) & value.is_not(None))
                .order_by(value, visible.c.id, rows.c.id)
            )
        value = visible.c[calendar.time]
        return sqlalchemy.select(row, value.label("moment"), sqlalchemy.null()).order_by(
            value, visible.c.id
        )

    @classmethod
    def select_visible_rows(
        cls, account: Account | None, owner: StoredSubject | None = None
    ) -> sqlalchemy.Subquery:
        rows = sqlalchemy.select(cls.__table__)
        if owner:
            rows = rows.where(cls.__table__.c[owner.record.link_column] == owner.id)
        if cls.has_page():
            rows = rows.where(cls.is_visible_to(account))
        elif cls.record.holds_a_sign_in(cls.records):
            # A record without a page is not a subject. Its sign-in names the owner.
            key = cls.__table__.c[cls.record.key_field.name]
            rows = rows.where(Connection.is_owned_by(key, account))
        # A record can count its own rows, so each read needs its own name in the SQL.
        return rows.subquery()

    @classmethod
    async def get_id_by_name(cls, session: AsyncSession, account: Account, name: str) -> int:
        """The id of the one row that ``account`` sees with ``name`` as its title or its key,
        in upper or lower case, or else as its id."""
        fields = [field for field in (cls.record.title_field, cls.record.key_field) if field]
        names = [
            sqlalchemy.func.lower(sqlalchemy.cast(cls.__table__.c[field.name], sqlalchemy.Text))
            for field in fields
        ]
        # A second id is enough to show that the name is not unique.
        ids = sqlalchemy.select(cls.id).where(cls.is_visible_to(account)).limit(2)
        try:
            # The order with the number 1 can have the id 2, so the name comes first.
            named = await session.scalars(ids.where(sqlalchemy.func.lower(name).in_(names)))
            if row_id := named.one_or_none():
                return row_id
            return (
                await session.scalars(ids.where(sqlalchemy.cast(cls.id, sqlalchemy.Text) == name))
            ).one()
        except (MultipleResultsFound, NoResultFound) as error:
            raise ValidationError(
                f"'{name}' does not name exactly one {cls.record.get_label()}. Check the "
                "name, or give the number at the end of the address of its page."
            ) from error

    @classmethod
    def get_field_value(
        cls, field: spec.Field, row: sqlalchemy.FromClause, account: Account | None
    ) -> sqlalchemy.ColumnElement:
        if field.is_counted:
            return cls.select_counted_field(field, account, row).scalar_subquery()
        return row.c[field.name]

    @classmethod
    def select_counted_field(
        cls, field: spec.Field, account: Account | None, row: sqlalchemy.FromClause | None = None
    ) -> sqlalchemy.Select:
        """The number of the counted ``field``, over the rows that ``account`` sees. With
        ``row``, a row of this record in an outer query, it is the number of that row.
        Without ``row``, ``field`` is a field of the app, and this record starts its path."""
        # A table has no truth value.
        # ast-grep-ignore: rule-2
        holder = cls.record if row is not None else None
        visited, last_field = field.find_count_path(holder, cls.records)
        first, *listed = visited
        model = cls.get_model(first.name)
        target = model.select_visible_rows(account)
        rows = target
        conditions = []
        starts_at_a_list = field.path.partition(".")[0] not in cls.records
        if starts_at_a_list:
            conditions.append(target.c[holder.link_column] == row.c.id)
        for record in listed:
            link = model.record.link_column
            model = cls.get_model(record.name)
            child = model.select_visible_rows(account)
            rows = rows.join(child, child.c[link] == target.c.id)
            target = child
        if field.days:
            conditions.append(
                target.c.created_at >= sqlalchemy.func.now() - datetime.timedelta(days=field.days)
            )
        fields = model.record.fields_by_name
        for name in field.where:
            where_field = fields[name]
            column = model.get_field_value(where_field, target, account)
            expected = field.get_where_value(name, holder)
            if type(expected) is spec.Field and expected.many:
                listed_rows = cls.get_model(expected.type).select_visible_rows(account)
                ids_listed_by_row = sqlalchemy.select(listed_rows.c.id).where(
                    listed_rows.c[holder.link_column] == row.c.id
                )
                conditions.append(column.in_(ids_listed_by_row.correlate(row)))
            elif type(expected) is spec.Field:
                conditions.append(column == cls.get_field_value(expected, row, account))
            elif where_field.links_to_row(cls.records):
                # A link holds the id of a row, and the file names the row by its key.
                linked = cls.get_model(where_field.type)
                linked_rows = linked.select_visible_rows(account)
                key = linked_rows.c[linked.record.key_field.name]
                conditions.append(
                    column.in_(sqlalchemy.select(linked_rows.c.id).where(key == expected))
                )
            else:
                conditions.append(column == expected)
        if last_field:
            column = model.get_field_value(last_field, target, account)
            if field.count:
                number = sqlalchemy.func.count(column.distinct())
            elif field.median:
                number = sqlalchemy.cast(
                    sqlalchemy.func.percentile_cont(0.5).within_group(column), Number
                )
            elif field.sum:
                number = sqlalchemy.cast(sqlalchemy.func.sum(column), Number)
            else:
                number = sqlalchemy.func.max(column)
        else:
            number = sqlalchemy.func.count()
        # The number reads the row of the outer query, and no other table of it.
        return sqlalchemy.select(number).select_from(rows).where(*conditions).correlate(row)

    @classmethod
    def is_visible_to_guest(
        cls, rows: sqlalchemy.FromClause, guest: str | None
    ) -> sqlalchemy.ColumnElement[bool]:
        """A guest sees the rows that name the guest in the ``guest`` field. An operator and a
        step give no guest, and this rule hides no row from them."""
        if not guest:
            return sqlalchemy.true()
        if field := cls.record.guest_field:
            return rows.c[field.name] == guest
        return sqlalchemy.false()

    def is_seen_by_guest(self, guest: str | None) -> bool:
        if not guest:
            return True
        field = self.record.guest_field
        return bool(field) and self.read_value(field.name) == guest

    @classmethod
    async def get_visible_row(cls, session: AsyncSession, row_id: int, guest: str | None) -> Self:
        """Raises ``RowNotFoundError`` also for a row that the caller does not see, so the
        answer does not tell that the row exists."""
        account = await Account.get_current(session)
        row = await session.scalar(
            sqlalchemy.select(cls).where(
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
    def select_rows(cls, rows: sqlalchemy.FromClause) -> sqlalchemy.Select:
        """A ``user`` field gives the username of its account, not the id that the column
        holds."""
        fields = cls.record.fields_by_name
        columns = []
        for column in rows.c:
            if field := fields.get(column.name):
                column = field.get_type(cls.records).select_value(column)
            columns.append(column)
        return sqlalchemy.select(*columns)

    @classmethod
    def list_row_fields(cls, rows: Iterable[sqlalchemy.RowMapping]) -> list[dict]:
        """The fields of each of ``rows``, which come from ``select_rows``, by name. A field
        that is no column, such as a list of rows, is not in them."""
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
        """The fields of a row as a step reads them. A link holds the fields of the linked
        row, and a ``many`` field that lists a record holds its rows. A link inside a linked
        or listed row holds the id of its row."""
        table = cls.__table__
        row = (await session.execute(cls.select_rows(table).where(table.c.id == row_id))).mappings()
        [values] = cls.list_row_fields([row.one()])
        for field in cls.record.stored_fields:
            values[field.name] = await field.get_type(cls.records).read_rows(
                session, cls, row_id, values.get(field.name)
            )
        return values

    @classmethod
    async def read_keys(
        cls, session: AsyncSession, row_ids: Sequence[int | None], guest: str | None
    ) -> dict[int, str | None]:
        """The key of each row of ``row_ids`` that ``guest`` sees, by its id. The key is None
        for a record with no key field."""
        table = cls.__table__
        row_ids = [row_id for row_id in row_ids if row_id]
        key = cls.record.key_field
        visible = cls.is_visible_to_guest(table, guest)
        if not key:
            if guest:
                query = sqlalchemy.select(table.c.id).where(table.c.id.in_(row_ids), visible)
                return dict.fromkeys(await session.scalars(query))
            return dict.fromkeys(row_ids)
        found = await session.execute(
            sqlalchemy.select(table.c.id, table.c[key.name]).where(table.c.id.in_(row_ids), visible)
        )
        return {row_id: str(value) for row_id, value in found.all()}

    @classmethod
    async def list_linking_ids(
        cls, session: AsyncSession, keys: Sequence[tuple[str, int]]
    ) -> dict[tuple[str, int], list[int]]:
        table = cls.__table__
        linking_ids = {key: [] for key in keys}
        for field in cls.record.fields:
            row_ids = [row_id for record_name, row_id in keys if record_name == field.type]
            if not row_ids:
                continue
            if field.many:
                # A listed row names the row that lists it.
                listed = cls.get_model(field.type).__table__
                linked_id, linking_id = listed.c.id, listed.c[cls.record.link_column]
            else:
                linked_id, linking_id = table.c[field.name], table.c.id
            query = sqlalchemy.select(linked_id, linking_id).where(
                linked_id.in_(row_ids), linking_id.is_not(None)
            )
            # A change starts the workflows of the linking rows in this order.
            for row_id, found in await session.execute(query.order_by(linking_id)):
                linking_ids[field.type, row_id].append(found)
        return linking_ids

    @classmethod
    async def get_row_id(
        cls,
        session: AsyncSession,
        name: str,
        value: object,
        *,
        field: spec.Field | None = None,
        guest: str | None = None,
    ) -> int:
        """The id of the row whose ``field``, by default the key, holds ``value``, which the
        link ``name`` gives. Raises ``RowRefusedError`` for a value that names no row that
        ``guest`` sees, or more than one."""
        table = cls.__table__
        field = field or cls.record.key_field
        kind = "key" if field.key else "value"
        # The key of a listed record is unique only among the rows of one owner row, and a
        # field that is no key is not unique, so a value can name more than one row.
        query = sqlalchemy.select(table.c.id).where(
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
    async def check_values(cls, session: AsyncSession, values: dict) -> dict:
        """``values``, by field name, after the checks that need no other row. A granted
        account comes back as its id, not as its name."""
        for field in cls.record.fields:
            value = values.get(field.name)
            # Null empties the field, and an empty text is the slug of no agent.
            # ast-grep-ignore: rule-2
            if value is not None:
                await field.get_type(cls.records).check_value(session, value)
        return await check_granted_accounts(cls.record.fields, values)

    @classmethod
    async def get_link_columns(
        cls, session: AsyncSession, values: dict, guest: str | None = None
    ) -> dict:
        columns = {}
        for link in cls.record.list_link_fields(cls.records):
            if link.name not in values:
                continue
            row_id = None
            # An empty text is a key too, and it names no row.
            # ast-grep-ignore: rule-2
            if values[link.name] is not None:
                row_id = await cls.get_model(link.type).get_row_id(
                    session, link.name, values[link.name], guest=guest
                )
            columns[link.name] = row_id
            # When the linked record lists rows of this one, the link also puts the row in
            # that list.
            owner_link = cls.records[link.type].link_column
            if owner_link in cls.__table__.c:
                columns[owner_link] = row_id
        return columns

    @classmethod
    async def get_columns(
        cls, session: AsyncSession, values: dict, guest: str | None = None
    ) -> dict:
        links = await cls.get_link_columns(session, values, guest)
        app = cls.get_app()
        columns = {}
        for field in cls.record.list_column_fields(cls.records):
            if field.name in values and field.name not in links:
                field_type = field.get_type(cls.records)
                columns[field.name] = await field_type.get_column_value(
                    session, app, values[field.name]
                )
        return columns | links

    @classmethod
    def make_key(cls, title: str) -> str:
        name = cls.record.title_field.name
        words = "".join(
            character if character.isalpha() or character.isdigit() else " "
            for character in title.lower()
        ).split()
        key = "-".join(words)
        if not key:
            raise RowRefusedError("Give a name with a letter or a digit.", name=name)
        key_field = cls.record.key_field
        limit = key_field.max_length or key_field.get_type(cls.records).max_length
        if limit and len(key) > limit:
            raise RowRefusedError(f"Use a shorter name, at most {limit} characters.", name=name)
        return key

    @classmethod
    async def insert_columns(
        cls, session: AsyncSession, columns: dict, *, keeps_stored: bool = False
    ) -> int | None:
        """The id of the new row. With ``keeps_stored``, a row with the same key stays as it
        is, and the answer is None."""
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
        """Add a row, or write ``columns`` to the row with the same key, which ``identity``
        finds and which keeps its value of the column ``kept``. Give the id of a new row, or
        None, and what changed. A new row gives no change of a row that lists it."""
        # The insert comes before the read, so two saves of one new key make one row.
        row_id = await cls.insert_columns(session, columns, keeps_stored=True)
        if row_id:
            changed = Changes()
            changed.add(cls.record, row_id, cls.list_changed_fields(columns))
            return row_id, changed
        query = sqlalchemy.select(cls.__table__).filter_by(**identity)
        stored = (await session.execute(query)).mappings().one()
        if kept and stored[kept]:
            columns = {name: value for name, value in columns.items() if name != kept}
        return None, await cls.update_columns(session, stored, columns)

    @classmethod
    async def update_row(
        cls, session: AsyncSession, row_id: int, values: dict, guest: str | None = None
    ) -> Changes:
        values = await cls.check_values(session, values)
        columns = await cls.get_columns(session, values, guest)
        query = sqlalchemy.select(cls.__table__).filter_by(id=row_id)
        stored = (await session.execute(query)).mappings().one()
        return await cls.update_columns(session, stored, columns)

    @classmethod
    async def update_columns(
        cls, session: AsyncSession, stored: sqlalchemy.RowMapping, columns: dict
    ) -> Changes:
        changed = Changes()
        differing = await cls.write_differing(session, stored, columns, changed)
        # A move between lists changes the row that the row left and the one that it joined.
        for owner, field in cls.list_owners():
            if owner.link_column in differing:
                for owner_id in (stored[owner.link_column], differing[owner.link_column]):
                    if owner_id:
                        changed.add(owner, owner_id, [field.name])
        return changed

    @classmethod
    async def write_differing(
        cls, session: AsyncSession, stored: sqlalchemy.RowMapping, columns: dict, changed: Changes
    ) -> dict:
        table = cls.__table__
        row_id = stored["id"]
        differing = {
            name: value for name, value in columns.items() if cls.is_changed(value, stored[name])
        }
        if differing:
            await session.execute(
                sqlalchemy.update(table).where(table.c.id == row_id).values(differing)
            )
            await cls.set_timers(session, row_id, differing)
            changed.add(cls.record, row_id, cls.list_changed_fields(differing, stored))
        return differing

    @staticmethod
    def is_changed(value, stored) -> bool:
        # A row reads a file as a new ``File``, so the id tells whether it is the same file.
        if type(value) is File:
            return not stored or value.id != stored.id
        # The column of a list keeps a null as an empty list.
        if type(stored) is list:
            return (value or []) != stored
        # Python compares two times by their instant, and an int with a float by their value.
        return value != stored

    @classmethod
    def list_changed_fields(
        cls, columns: dict, stored: sqlalchemy.RowMapping | None = None
    ) -> list[str]:
        """The fields that a write of ``columns`` changes for a person who reads the row.
        Without ``stored``, the row is new."""
        return [
            field.name
            for field in cls.record.fields
            if field.get_type(cls.records).is_written(cls, columns, stored)
        ]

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
        """Save ``rows``, which a step gives, as the rows that the row ``row_id`` lists in
        ``field``. ``original`` holds those rows as the step read them. With a key, a row
        with a listed key keeps the fields that ``rows`` leave out, and a listed row that
        ``rows`` leave out stays. Without a key, ``rows`` replace the list.

        Give how many rows each change touched. ``changed`` gets each new or changed row and
        this row, and no other row that lists one of them. A key twice, and a row that the
        record refuses, fail the run with a reason that starts with ``failure``."""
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
            keys = [row[key] for row in rows] if key else []
            if twice := sorted({str(each) for each in keys if keys.count(each) > 1}):
                raise RowRefusedError(
                    f"the key '{twice[0]}' is in the answer more than once. Give each row a "
                    "key of its own."
                )
            # The ids keep the order of the list, and ``has_same_rows`` compares in that order.
            query = sqlalchemy.select(table).filter_by(**belonging).order_by(table.c.id)
            stored_rows = (await session.execute(query)).mappings().all()
            new_rows = []
            for row in rows:
                row_key = f" with the key '{row[key]}'" if key else ""
                columns = await listed._get_given_columns(
                    session,
                    row,
                    read_rows.get(row[key]) if key else None,
                    refusal=f"{failure} cannot save the row{row_key} in '{field.name}'.",
                )
                new_rows.append(columns | belonging)
            if key:
                by_key = {stored[key]: stored for stored in stored_rows}
                kept_rows = [by_key.get(each) for each in keys]
            elif listed.has_same_rows(stored_rows, new_rows):
                kept_rows = stored_rows
            else:
                kept_rows = [None] * len(rows)
                removed = await session.execute(sqlalchemy.delete(table).filter_by(**belonging))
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
                    if not each.lists_rows(cls.records) or row.get(each.name) is None:
                        continue
                    await listed.save_rows(
                        session,
                        listed_id,
                        each,
                        row[each.name],
                        # The step read no rows below its listed rows.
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
    async def _get_given_columns(
        cls, session: AsyncSession, row: dict, as_read: dict | None, *, refusal: str
    ) -> dict:
        """``refusal`` starts the reason when ``row``, which a step gives, fills an
        approval."""
        changes = row
        if as_read:
            # A step that gives a whole row back must not write back what it read of the
            # fields that it did not change. The step read the id of a linked row and gives
            # its key, so a link always differs.
            changes = {name: value for name, value in row.items() if value != as_read.get(name)}
        for field in cls.record.list_fields_of("approval"):
            # Even an empty object is a value.
            # ast-grep-ignore: rule-2
            if changes.get(field.name) is not None:
                raise FatalError(
                    f"{refusal} A step cannot write an approval to '{field.name}'. "
                    "Leave out the field or give null to empty it."
                )
        checked = await cls.check_values(session, changes)
        return await cls.get_columns(session, checked)

    @classmethod
    def has_same_rows(
        cls, stored_rows: Sequence[sqlalchemy.RowMapping], new_rows: Sequence[dict]
    ) -> bool:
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
        """Give how many rows of this record went. DBOS cancels a run outside the transaction
        of ``session``, so a run stays cancelled when the delete fails."""
        removed = [(cls, rows)]
        # Postgres deletes with a row each row that it lists, so those runs must stop too.
        # The loop also reads what it appends, because a listed row can list rows of its own.
        for model, owner_rows in removed:
            for field in model.record.fields:
                if not field.lists_rows(cls.records):
                    continue
                listed = cls.get_model(field.type)
                owner_link = listed.__table__.c[model.record.link_column]
                query = sqlalchemy.select(listed).where(
                    owner_link.in_([row.id for row in owner_rows])
                )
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
            sqlalchemy.delete(table).where(table.c.id.in_([row.id for row in rows]))
        )
        return result.rowcount

    @classmethod
    async def set_timers(cls, session: AsyncSession, row_id: int, columns: dict) -> None:
        app = cls.get_app()
        table = cls.__table__
        for workflow in app.manifest.workflows:
            # A write gives only the columns that it changes.
            if workflow.record != cls.record.name or workflow.runs.time_field not in columns:
                continue
            # Postgres keeps a time with no time zone in its own time zone. The timer compares
            # its time with the row, so it takes the time that the row holds.
            held = table.c[workflow.runs.time_field]
            time = await session.scalar(sqlalchemy.select(held).where(table.c.id == row_id))
            await cls.set_timer(session, f"{app.name}.{workflow.name}", row_id, time)

    @staticmethod
    async def set_timer(
        session: AsyncSession, kind: str, row_id: int, time: datetime.datetime | None
    ) -> None:
        """``time`` is the time that the row holds. ``kind`` names the workflow, because a run of
        an earlier App file finds no class for a workflow that came later."""
        now = datetime.datetime.now(datetime.UTC)
        if not time or time <= now:
            return
        instant = time.astimezone(datetime.UTC)
        # The id names the instant, so the same time written twice sets one timer, which keeps
        # the account of the first write.
        options: EnqueueOptions = {
            "workflow_name": constants.TIMER_WORKFLOW,
            "queue_name": TASK_QUEUE,
            "workflow_id": f"{constants.TIMER_WORKFLOW}:{kind}:{row_id}:{instant.isoformat()}",
            "delay_seconds": (instant - now).total_seconds(),
        }
        await enqueue_in_transaction(
            session, options, kind, row_id, instant.isoformat(), current_account_id.get()
        )
