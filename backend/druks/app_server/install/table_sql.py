"""The SQL that the tables of the apps need in the apps database. A new app server lists the
changes of the App files, and writes the migrations of the Python apps. It runs none of it:
``table_changes`` does that in core."""

import io

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations, ops
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import Connection, inspect, text
from sqlalchemy.schema import AddConstraint, CreateTable
from sqlalchemy_encrypted_field import EncryptedBytes, EncryptedJson, EncryptedText

from druks.database import get_app_metadata, list_migration_histories
from druks.manifests.exceptions import TableChangeError
from druks.manifests.tables import get_table_owner, list_table_changes
from druks.registry import get_app, iter_apps
from druks.settings import list_disabled_apps


def list_app_file_changes(connection: Connection) -> dict:
    """In the app server: what the tables of each App file need in the apps database, for core to
    run. ``changes`` holds each change with its app, its table, its kind and its SQL. A new
    table also has its columns, and its links apart, because core fills a table before it
    adds its links. ``kept`` holds a line for each table and column that Druks keeps, and
    ``refusals`` a line for each App file that ``druks init-db`` would refuse."""
    changes = []
    kept = []
    refusals = []
    for app in iter_apps():
        if not app.manifest:
            continue
        try:
            new_tables, operations, lines, _ = list_table_changes(connection, app)
        except TableChangeError as error:
            refusals.append(str(error))
            continue
        kept += lines
        for table in new_tables:
            create = CreateTable(table, include_foreign_key_constraints=[])
            changes.append(
                {
                    "app": app.name,
                    "table": table.name,
                    "kind": "create_table",
                    "sql": [_get_sql(connection, create)],
                    "columns": [column.name for column in table.columns],
                    "links": [
                        {
                            "column": link.column_keys[0],
                            "target": link.referred_table.name,
                            "sql": _get_sql(
                                connection, AddConstraint(link, isolate_from_table=False)
                            ),
                        }
                        for link in table.foreign_key_constraints
                    ],
                }
            )
        for operation in operations:
            # ast-grep-ignore: rule-3 -- Alembic gives a class for each kind of change.
            is_empty_column = isinstance(operation, ops.AddColumnOp) and operation.column.nullable
            # ast-grep-ignore: rule-3 -- An UPDATE of Alembic has its table in the statement.
            is_update = isinstance(operation, ops.ExecuteSQLOp)
            changes.append(
                {
                    "app": app.name,
                    "table": operation.sqltext.table.name if is_update else operation.table_name,
                    "kind": "add_empty_column" if is_empty_column else "change",
                    "sql": _get_operation_sql(connection, operation),
                }
            )
    return {"changes": changes, "kept": kept, "refusals": refusals}


class _StatementBuffer(io.StringIO):
    """The SQL that Alembic writes in place of running it. Alembic writes one statement at a
    time, and SQL that an author writes can hold a semicolon, so this never splits text."""

    def __init__(self) -> None:
        super().__init__()
        self.statements: list[str] = []

    def write(self, sql: str) -> int:
        statement = sql.strip().rstrip("; \n")
        # Core holds the transaction.
        if statement.upper() not in ("", "BEGIN", "COMMIT") and not statement.startswith(
            "-- Running "
        ):
            self.statements.append(statement)
        return len(sql)


def list_python_app_migrations(
    connection: Connection, loaded_apps: list[str], core_revisions: dict[str, str]
) -> dict:
    """In the app server: the migrations that the tables of each of ``loaded_apps`` need, as SQL for
    core to run. ``core_revisions`` holds the revision of the tables that core has of an app.

    ``new`` makes the tables of an app that has none in the apps database. When core has
    them, ``new`` ends at the revision of core, so that core can copy the rows. ``changes``
    then goes on to the newest revision. ``tables`` holds the tables that the app has in the
    apps database, for the backup, and ``encrypted`` holds the table and the name of each
    encrypted column. ``refusals`` holds a line for each app whose migrations cannot become
    SQL."""
    migrations = []
    refusals = []
    in_apps = inspect(connection).get_table_names()
    # A turned-off app keeps its tables, so its name counts too.
    loaded_and_disabled_apps = {*loaded_apps, *list_disabled_apps()}
    # Alembic opens no database for SQL, and reads only the kind of it in the address. With no
    # address it reads the settings of the environment, which the app server does not have.
    for name, version_table, config in list_migration_histories("postgresql+psycopg://"):
        if name not in loaded_apps:
            continue
        revision = None
        if version_table in in_apps:
            revision = connection.scalar(text(f'SELECT version_num FROM "{version_table}"'))
        in_core = core_revisions.get(name)
        new = []
        changes = []
        try:
            if not revision:
                new = _get_migration_sql(config, "", in_core or "head")
            if revision or in_core:
                changes = _get_migration_sql(config, revision or in_core, "head")
        except CommandError as error:
            refusals.append(
                f"The migrations of the app {name} do not fit its tables, which are at the "
                f"revision {revision or in_core}: {error}. Install a commit that has this "
                "revision."
            )
            continue
        except Exception as error:  # noqa: BLE001 — the code of a migration fails in any way
            refusals.append(
                f"The migrations of the app {name} cannot become SQL: {type(error).__name__}: "
                f"{error}. A migration cannot read the database. Write each change with the "
                "operations of Alembic, or as SQL in op.execute()."
            )
            continue
        tables = get_app_metadata(get_app(name)).tables.values()
        if new or changes:
            migrations.append(
                {
                    "app": name,
                    "new": new,
                    "changes": changes,
                    "tables": [
                        table
                        for table in sorted(in_apps)
                        if get_table_owner(table, loaded_and_disabled_apps) == name
                    ],
                    "encrypted": [
                        [table.name, column.name]
                        for table in tables
                        for column in table.columns
                        # ast-grep-ignore: rule-3 -- The type of a column of an author.
                        if isinstance(column.type, EncryptedBytes | EncryptedJson | EncryptedText)
                    ],
                }
            )
    return {"migrations": migrations, "refusals": refusals}


def _get_migration_sql(config: Config, start_revision: str, end_revision: str) -> list[str]:
    config.output_buffer = buffer = _StatementBuffer()
    if start_revision:
        # Alembic refuses a range from a revision to itself.
        head = ScriptDirectory.from_config(config).get_current_head()
        if start_revision == head:
            return []
    command.upgrade(
        config, f"{start_revision}:{end_revision}" if start_revision else end_revision, sql=True
    )
    return buffer.statements


def _get_sql(connection: Connection, statement: CreateTable | AddConstraint) -> str:
    return " ".join(str(statement.compile(dialect=connection.dialect)).split())


def _get_operation_sql(connection: Connection, operation: ops.MigrateOperation) -> list[str]:
    """The SQL of one change, as Alembic writes it for a database that it does not open."""
    script = io.StringIO()
    context = MigrationContext.configure(
        dialect=connection.dialect,
        opts={"as_sql": True, "output_buffer": script, "literal_binds": True},
    )
    Operations(context).invoke(operation)
    return [" ".join(part.split()) for part in script.getvalue().split(";\n") if part.strip()]
