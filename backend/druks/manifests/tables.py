"""An App file has no migration files. The tables in the database are the only state, and Druks
compares them with the file."""

import logging
import sys

from alembic.autogenerate import produce_migrations
from alembic.autogenerate.rewriter import Rewriter
from alembic.migration import MigrationContext
from alembic.operations import Operations, ops
from sqlalchemy import Column, Connection, Table, func, inspect, sql, update
from sqlalchemy.exc import IntegrityError

from druks.apps import App
from druks.database import get_app_metadata
from druks.models import Base
from druks.registry import iter_apps
from druks.settings import list_disabled_apps

from .exceptions import TableChangeError, TableMismatchError

logger = logging.getLogger(__name__)


def change_file_tables(connection: Connection) -> None:
    """Change the tables of each enabled App file to match its file. The caller holds the
    transaction, so that one refusal changes no table."""
    for app in [app for app in iter_apps() if app.has_app_file]:
        new_tables, changes, kept, _ = list_table_changes(connection, app)
        for line in kept:
            logger.info(line)
        # The new tables come first, so a new link of an old table finds its table.
        # create_all also makes two tables that link each other.
        Base.metadata.create_all(connection, tables=new_tables)
        operations = Operations(MigrationContext.configure(connection))
        records = get_records(app)
        for change in changes:
            try:
                operations.invoke(change)
            except IntegrityError as error:
                # PostgreSQL names the column, and a duplicate value in its detail.
                diagnostic = error.orig.diag
                reason = " ".join(
                    filter(None, [f"{diagnostic.message_primary}.", diagnostic.message_detail])
                )
                raise TableChangeError(
                    f"The rows of the record '{records[change.table_name]}' of the App file "
                    f"'{app.name}' do not fit the file: {reason} Change the rows, or put the "
                    "file back."
                ) from error


def list_refused_changes(connection: Connection) -> dict[str, str]:
    """Why ``change_file_tables`` refuses an App file, by app. It changes no table."""
    refusals = {}
    for app in [app for app in iter_apps() if app.has_app_file]:
        try:
            list_table_changes(connection, app)
        except TableChangeError as error:
            refusals[app.name] = str(error)
    return refusals


def check_file_tables(connection: Connection) -> None:
    """Raise ``TableMismatchError`` when the tables of an enabled App file do not match the
    file. It changes no table: only ``druks init-db`` does. A table or a column that
    ``druks init-db`` keeps is no mismatch."""
    mismatches = []
    for app in [app for app in iter_apps() if app.has_app_file]:
        try:
            new_tables, changes, _, differences = list_table_changes(connection, app)
        except TableChangeError as error:
            mismatch = str(error)
        else:
            if not (new_tables or changes):
                continue
            mismatch = (
                f"The tables of the App file '{app.name}' do not match the file. "
                f"`druks init-db` would {'; '.join(differences)}."
            )
        mismatches.append(
            f"{mismatch} To start Druks without the app, set `enabled = false` under "
            f"`[apps.{app.name}]` in druks.toml."
        )
    if mismatches:
        raise TableMismatchError(
            "\n".join([*mismatches, "Run `druks init-db`, then start Druks again."])
        )


def list_table_changes(
    connection: Connection, app: type[App]
) -> tuple[list[Table], list[ops.MigrateOperation], list[str], list[str]]:
    """What ``druks init-db`` does to the tables of ``app``: the new tables, the changes of
    the other tables, a log line for each table and column that the file dropped and Druks
    keeps, and a line for each difference. Raise ``TableChangeError`` for a changed type or
    link of a field, and for a new key on a record that has rows."""
    records = get_records(app)
    in_database = set(inspect(connection).get_table_names())
    kept = _list_kept_tables(app, in_database)
    new_tables = [Base.metadata.tables[table] for table in records if table not in in_database]
    differences = [f"make the table '{table.name}'" for table in new_tables]
    old_tables = in_database & set(records)
    if not old_tables:
        # With no table to compare, Alembic would still read each table of the database.
        return new_tables, [], kept, differences
    scoped = get_app_metadata(app)
    # ``scoped`` also holds tables of Druks, for the foreign keys, and the database also holds
    # tables that Druks keeps. Neither kind is part of this comparison.
    context = MigrationContext.configure(
        connection,
        opts={
            "include_name": lambda name, type_, parents: type_ != "table" or name in old_tables,
            "include_object": lambda item, name, type_, reflected, compare_to: (
                type_ != "table" or name in old_tables
            ),
        },
    )
    rewriter = Rewriter()

    @rewriter.rewrites(ops.DropColumnOp)
    def keep_column(context, revision, change):
        column = change.to_column()
        kept.append(
            f"The App file '{app.name}' gives the record '{records[change.table_name]}' no "
            f"column '{column.name}'. Druks keeps the column '{column.name}' of the table "
            f"'{change.table_name}' with its data."
        )
        if column.nullable:
            # With no operation returned, the column and its data stay.
            return
        differences.append(
            f"let the column '{column.name}' of the table '{change.table_name}' take an empty value"
        )
        # A new row gives a kept column no value.
        return ops.AlterColumnOp(
            change.table_name, column.name, modify_nullable=True, existing_type=column.type
        )

    @rewriter.rewrites(ops.AlterColumnOp)
    def alter_column(context, revision, change):
        # Druks converts no data, so a column keeps its type.
        if change.modify_type:
            raise TableChangeError(
                f"The App file '{app.name}' changes the type of the field "
                f"'{change.column_name}' of the record '{records[change.table_name]}'. The "
                f"table holds {change.existing_type.compile(connection.dialect)}, and the file "
                f"gives {change.modify_type.compile(connection.dialect)}. Put the old type "
                "back, or give the field a new name."
            )
        column_name = f"the column '{change.column_name}' of the table '{change.table_name}'"
        empty_value = "an empty value" if change.modify_nullable else "no empty value"
        differences.append(f"let {column_name} take {empty_value}")
        column = scoped.tables[change.table_name].c[change.column_name]
        # False asks for NOT NULL, and None leaves the column as it is.
        if change.modify_nullable is False and column.default:
            # created_at and updated_at come back with the first workflow of a record,
            # and created_at with the first counted field that reads it by ``days``. A
            # row added before that has no value for them.
            return [_fill_empty_values(change.table_name, column), change]
        return change

    @rewriter.rewrites(ops.DropConstraintOp)
    def keep_link(context, revision, change):
        if change.constraint_type == "foreignkey":
            link = change.to_constraint()
            field = link.column_keys[0]
            if field in scoped.tables[change.table_name].c:
                raise TableChangeError(
                    f"The App file '{app.name}' changes the record that the field '{field}' "
                    f"of the record '{records[change.table_name]}' links. The table links "
                    f"the table '{link.referred_table.name}'. Put the old record back, or "
                    "give the field a new name."
                )
            # The column of a removed field keeps its link, so its data stays whole.
            return
        differences.append(
            f"remove the unique rule '{change.constraint_name}' from the table "
            f"'{change.table_name}'"
        )
        return change

    @rewriter.rewrites(ops.CreateUniqueConstraintOp)
    def add_unique(context, revision, change):
        differences.append(
            f"add a unique rule on {', '.join(repr(name) for name in change.columns)} to "
            f"the table '{change.table_name}'"
        )
        return change

    @rewriter.rewrites(ops.AddColumnOp)
    def add_column(context, revision, change):
        column = change.column
        differences.append(f"add the column '{column.name}' to the table '{change.table_name}'")
        if column.default and not column.nullable:
            return _add_filled_column(change.table_name, column)
        rows = sql.select(func.count()).select_from(sql.table(change.table_name))
        # A key has no default, and a row that exists has no value for it.
        if not column.nullable and connection.scalar(rows):
            raise TableChangeError(
                f"The App file '{app.name}' adds the key '{column.name}' to the record "
                f"'{records[change.table_name]}', and the rows of the record have no value "
                "for it. Add the field without 'key', fill it on each row, then add 'key'."
            )
        if column.unique:
            # Alembic adds the unique rule of a new key field with an operation of its own.
            return ops.AddColumnOp(
                change.table_name, Column(column.name, column.type, nullable=column.nullable)
            )
        return change

    script = produce_migrations(context, scoped)
    # Druks applies only the upgrade. A rewrite of its reverse would log each kept
    # column twice.
    script.downgrade_ops = ops.DowngradeOps([])
    rewriter(context, None, [script])
    changes = [change for table in script.upgrade_ops.ops for change in table.ops]
    return new_tables, changes, kept, differences


def _list_kept_tables(app: type[App], in_database: set[str]) -> list[str]:
    """A log line for each table of ``app`` in the database that its file has no record for."""
    # A turned-off app keeps its tables, so its prefix counts too.
    names = {other.name for other in iter_apps()} | list_disabled_apps()
    prefixes = [f"{name}_" for name in names]
    kept = []
    for table in sorted(in_database):
        # The tables of the app 'peer_tracker' start with 'peer_' too, so a table
        # belongs to the app with the longest prefix that starts its name.
        owner = max(
            (prefix for prefix in prefixes if table.startswith(prefix)), key=len, default=""
        )
        if owner == app.table_prefix and table not in Base.metadata.tables:
            kept.append(
                f"The App file '{app.name}' has no record for the table '{table}'. Druks "
                "keeps the table with its data."
            )
    return kept


def _fill_empty_values(table_name: str, column: Column) -> ops.ExecuteSQLOp:
    # A bare table, so the onupdate of updated_at does not run with the update.
    value = sql.column(column.name, column.type)
    rows = sql.table(table_name, value)
    if column.type.python_type is list:
        has_no_list = func.jsonb_typeof(value).is_distinct_from("array")
        return ops.ExecuteSQLOp(update(rows).where(has_no_list).values({value: []}))
    return ops.ExecuteSQLOp(update(rows).where(value.is_(None)).values({value: func.now()}))


def _add_filled_column(table_name: str, column: Column) -> list[ops.MigrateOperation]:
    # created_at, updated_at and a ``many`` field have a default only in Python. Each row
    # that exists takes the time of the change, or an empty list.
    server_default = func.now()
    if column.type.python_type is list:
        server_default = "[]"
    return [
        ops.AddColumnOp(
            table_name,
            Column(column.name, column.type, nullable=False, server_default=server_default),
        ),
        # The server default was only for the rows that exist.
        ops.AlterColumnOp(
            table_name, column.name, modify_server_default=None, existing_type=column.type
        ),
    ]


def get_records(app: type[App]) -> dict[str, str]:
    """The name of each record of the App file ``app``, by the name of its table."""
    module = sys.modules[f"{app.package}.manifest"]
    # The module holds one class for each record. Only its other names start with "_".
    return {
        value.__table__.name: name
        for name, value in vars(module).items()
        if not name.startswith("_")
    }
