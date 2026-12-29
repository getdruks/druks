"""The tables of the App files in the apps database. A new apps box lists what they need, and
core runs the changes with the login of the tables: no box changes a table."""

import asyncio
import io
import json
from asyncio.subprocess import PIPE
from datetime import UTC, datetime

from alembic.migration import MigrationContext
from alembic.operations import Operations, ops
from psycopg.sql import SQL, Identifier, Literal
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.schema import AddConstraint, CreateTable

from druks.manifests.constants import LONGEST_NAME
from druks.manifests.exceptions import TableChangeError
from druks.manifests.tables import list_table_changes
from druks.registry import iter_apps

from . import constants, schemas
from .copies import add_copies, read_copies
from .database import COPIED_TABLES, get_login_name

# Postgres takes at most 65535 values in one statement.
_IDS_IN_ONE_READ = 1000
# How the SQL of each kind of change starts, and that of a link of a new table.
_STARTS = {
    "create_table": ("CREATE TABLE {table} (",),
    "add_empty_column": ("ALTER TABLE {table} ADD ",),
    "change": ("ALTER TABLE {table} ", "UPDATE {table} SET "),
    "link": ("ALTER TABLE {table} ADD ",),
}
# A second statement, and a comment, which can turn off a rule of Squawk.
_REFUSED_IN_SQL = (";", "--", "/*")


def list_changes(connection: Connection) -> dict:
    """In the box: what the tables of each App file need in the apps database, for core to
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
                    "sql": [_write(connection, create)],
                    "columns": [column.name for column in table.columns],
                    "links": [
                        {
                            "column": link.column_keys[0],
                            "target": link.referred_table.name,
                            "sql": _write(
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
                    "sql": _write_operation(connection, operation),
                }
            )
    return {"changes": changes, "kept": kept, "refusals": refusals}


def _write(connection: Connection, statement: CreateTable | AddConstraint) -> str:
    return " ".join(str(statement.compile(dialect=connection.dialect)).split())


def _write_operation(connection: Connection, operation: ops.MigrateOperation) -> list[str]:
    """The SQL of one change, as Alembic writes it for a database that it does not open."""
    script = io.StringIO()
    context = MigrationContext.configure(
        dialect=connection.dialect,
        opts={"as_sql": True, "output_buffer": script, "literal_binds": True},
    )
    Operations(context).invoke(operation)
    return [" ".join(part.split()) for part in script.getvalue().split(";\n") if part.strip()]


def check_changes(changes: list[dict], apps: list[str]) -> None:
    """Raise ``TableChangeError`` for a change that is not on a table of one of ``apps``, the
    apps with an App file, or whose SQL is not one statement of its kind on that table. The
    box writes the SQL, and the box runs the code of the apps."""
    for change in changes:
        table = change["table"]
        if change["app"] not in apps or not table.startswith(f"{change['app']}_"):
            raise TableChangeError(
                f"The apps box asks for a change of the table '{table}', which is no table of "
                f"the App file '{change['app']}'. Druks changed no table. Read the code of "
                "the apps for what changes the tables of another app, and remove it."
            )
        if change["kind"] == "create_table" and len(change["sql"]) != 1:
            # Without its one CREATE TABLE, the table can be one that exists.
            raise TableChangeError(
                f"The apps box asks for the new table '{table}' with {len(change['sql'])} "
                "statements in place of one. Druks changed no table. Run the same version of "
                "Druks in web and in the box."
            )
        statements = [(change["kind"], statement) for statement in change["sql"]]
        statements += [("link", link["sql"]) for link in change.get("links", [])]
        for kind, statement in statements:
            starts = tuple(start.format(table=table) for start in _STARTS.get(kind, ()))
            if (
                not statement.startswith(starts)
                or any(mark in statement for mark in _REFUSED_IN_SQL)
                # Druks writes each statement on one line. Squawk counts the lines.
                or statement != " ".join(statement.split())
            ):
                raise TableChangeError(
                    f"The apps box asks for a change of the table '{table}' that Druks does "
                    f"not run: {statement} Druks changed no table. Run the same version of "
                    "Druks in web and in the box."
                )


async def examine_changes(changes: list[dict]) -> list[str]:
    """Give the SQL of ``changes``, which ``check_changes`` passed, to Squawk, and return a
    line for each finding. A new table has no rows and no reader, so Squawk does not get its
    SQL. A change with a finding gets the kind ``change``, whatever kind the box gave, so
    core backs up its table. Raise ``TableChangeError`` when Squawk did not examine the
    SQL."""
    examined = [
        (change, statement)
        for change in changes
        if change["kind"] != "create_table"
        for statement in change["sql"]
    ]
    if not examined:
        return []
    # One statement on each line, so the line of a finding names its statement.
    script = "\n".join(f"{statement};" for _, statement in examined)
    try:
        squawk = await asyncio.create_subprocess_exec(
            *constants.SQUAWK, stdin=PIPE, stdout=PIPE, stderr=PIPE
        )
    except OSError as error:
        raise TableChangeError(
            f"Squawk, which examines each change of a table, does not start: {error}. Druks "
            "changed no table. Run the installer again."
        ) from error
    output, log = await squawk.communicate(script.encode())
    try:
        findings = json.loads(output)
    except json.JSONDecodeError as error:
        reason = " ".join((output + log).decode(errors="replace").split())
        raise TableChangeError(
            "Squawk did not examine the changes of the tables. It ended with the code "
            f"{squawk.returncode}: {reason} Druks changed no table. Run the "
            "installer again."
        ) from error
    lines = []
    for finding in findings:
        change, statement = examined[finding["line"]]
        change["kind"] = "change"
        lines.append(f"{statement}: {finding['rule_name']}: {finding['message']}")
    return lines


async def apply_changes(
    core: AsyncConnection, apps: AsyncConnection, changes: list[dict]
) -> list[str]:
    """Run ``changes``, which ``check_changes`` passed, in the transaction of ``apps`` that the
    caller holds. A failure there changes no table.

    ``apps`` is a connection of the login of the tables, which is no superuser. The box
    wrote the SQL. SQL can leave a role that its session took. So the session itself has
    only the rights of that login.

    A new table of an App file that has no table in the apps database yet, and that the core
    database has, gets its rows from there, with the accounts, the sign-ins and the files
    that they name. This moves an App file from web to the box. The tables of core stay as
    they are, with each column that the file no longer has.

    Before a change that is not one of ``SAFE_KINDS``, back up the table. Return the name
    of each backup.

    Raise ``TableChangeError`` when the database refuses a statement."""
    in_apps = set(await apps.run_sync(lambda connection: inspect(connection).get_table_names()))
    in_core = set(await core.run_sync(lambda connection: inspect(connection).get_table_names()))
    # A change that waits for a lock fails, and the install can run again.
    await apps.execute(text("SET LOCAL lock_timeout = '5s'"))
    new_tables = [change for change in changes if change["kind"] == "create_table"]
    await _run(apps, [statement for change in new_tables for statement in change["sql"]])
    for change in new_tables:
        await _let_box_write(apps, change["table"])
    moved_tables = [
        change
        for change in new_tables
        if change["table"] in in_core
        # An app with a table in the apps database moved before, and its new table is new.
        and not any(table.startswith(f"{change['app']}_") for table in in_apps)
    ]
    for change in moved_tables:
        await _copy_rows(core, apps, change)
    await _copy_linked_rows(core, apps, moved_tables)
    # Two records can link each other, so the links come after the rows.
    await _run(apps, [link["sql"] for change in new_tables for link in change["links"]])
    backups = [
        await _back_up_table(apps, table)
        for table in sorted(
            {change["table"] for change in changes if change["kind"] not in constants.SAFE_KINDS}
        )
    ]
    await _run(
        apps,
        [
            statement
            for change in changes
            if change["kind"] != "create_table"
            for statement in change["sql"]
        ],
    )
    return backups


async def _back_up_table(apps: AsyncConnection, table: str) -> str:
    """Back up the rows of ``table`` for a person who restores them by hand, and drop the
    backups of it that are too old to keep. Return the name of the backup."""
    time = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
    # Postgres cuts a longer name, so a backup of a table with a long name has only its start.
    # The comment holds the whole name.
    name = f"{table[: LONGEST_NAME - len(time) - 1]}_{time}"
    schema = Identifier(constants.BACKUP_SCHEMA)
    names = {"backup": SQL(".").join([schema, Identifier(name)]), "table": Identifier(table)}
    statements = [
        # A request that still runs can write a row after the backup and before the change.
        SQL("LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE").format(**names),
        SQL("CREATE TABLE {backup} AS TABLE {table}").format(**names),
        SQL("COMMENT ON TABLE {backup} IS {of}").format(backup=names["backup"], of=Literal(table)),
    ]
    await _run(apps, [statement.as_string() for statement in statements])
    found = await apps.scalars(
        text(
            "SELECT relname FROM pg_class WHERE relnamespace = to_regnamespace(:schema)"
            " AND obj_description(oid, 'pg_class') = :table ORDER BY relname DESC"
        ),
        {"schema": constants.BACKUP_SCHEMA, "table": table},
    )
    kept = [SQL(".").join([schema, Identifier(backup)]) for backup in found.all()]
    await _run(
        apps,
        [
            SQL("DROP TABLE {backup}").format(backup=backup).as_string()
            for backup in kept[constants.BACKUPS_KEPT :]
        ],
    )
    return f"{constants.BACKUP_SCHEMA}.{name}"


async def _run(apps: AsyncConnection, statements: list[str]) -> None:
    """Run SQL that the box wrote, or that backs up a table before it."""
    for statement in statements:
        try:
            # The driver reads a percent sign as the start of a parameter.
            await apps.exec_driver_sql(statement.replace("%", "%%"))
        except DBAPIError as error:
            raise TableChangeError(
                "Druks did not change the tables of the apps: "
                f"{' '.join(str(error.orig).split())}. Change the App file or the rows that do "
                "not fit, then run `druks apps install` again."
            ) from error


async def _let_box_write(apps: AsyncConnection, table: str) -> None:
    """Give the login of the box its rights on the new ``table`` and on the sequence of its
    ids. The login of the tables owns both."""
    login = Identifier(get_login_name(apps.engine.url.database))
    grant = SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {login}")
    await apps.exec_driver_sql(grant.format(table=Identifier(table), login=login).as_string())
    find_sequence = text("SELECT pg_get_serial_sequence(quote_ident(:table), 'id')")
    if sequence := await apps.scalar(find_sequence, {"table": table}):
        # Postgres gives the name with its quotes.
        grant = SQL("GRANT USAGE ON SEQUENCE {sequence} TO {login}")
        await apps.exec_driver_sql(grant.format(sequence=SQL(sequence), login=login).as_string())


async def _copy_rows(core: AsyncConnection, apps: AsyncConnection, change: dict) -> None:
    """Copy each row of the new table of ``change`` from core, in each column that both
    tables have. Postgres writes the rows, so no value changes on the way. Then let the next
    row take the id that it would take in core. A run names its row by the id, so the id of
    a removed row would show the runs of that row."""
    table = change["table"]
    in_core = await core.run_sync(
        lambda connection: [column["name"] for column in inspect(connection).get_columns(table)]
    )
    names = {
        "table": Identifier(table),
        "columns": SQL(", ").join(
            Identifier(column) for column in change["columns"] if column in in_core
        ),
    }
    source = (await core.get_raw_connection()).driver_connection
    target = (await apps.get_raw_connection()).driver_connection
    async with (
        source.cursor() as reader,
        target.cursor() as writer,
        reader.copy(SQL("COPY {table} ({columns}) TO STDOUT").format(**names)) as rows,
        writer.copy(SQL("COPY {table} ({columns}) FROM STDIN").format(**names)) as copied,
    ):
        async for data in rows:
            await copied.write(data)
    find_sequence = text("SELECT pg_get_serial_sequence(quote_ident(:table), 'id')")
    name = await core.scalar(find_sequence, {"table": table})
    last = (await core.execute(text(f"SELECT last_value, is_called FROM {name}"))).one()
    await apps.execute(
        text("SELECT setval(pg_get_serial_sequence(quote_ident(:table), 'id'), :value, :called)"),
        {"table": table, "value": last.last_value, "called": last.is_called},
    )


async def _copy_linked_rows(
    core: AsyncConnection, apps: AsyncConnection, moved_tables: list[dict]
) -> None:
    """Copy the accounts, the sign-ins and the files that the rows of ``moved_tables`` name.
    The order is that of ``add_copies``, so that the move and a request do not block each
    other for good."""
    async with AsyncSession(core) as core_session, AsyncSession(apps) as apps_session:
        for linked, kind in COPIED_TABLES.items():
            ids = set()
            for change in moved_tables:
                for link in change["links"]:
                    if link["target"] == linked:
                        # A ``file`` column holds the id of its file.
                        read = SQL(
                            "SELECT DISTINCT {column}::text FROM {table} WHERE {column} IS NOT NULL"
                        ).format(
                            column=Identifier(link["column"]), table=Identifier(change["table"])
                        )
                        ids.update(await core_session.scalars(text(read.as_string())))
            ordered = sorted(ids)
            for start in range(0, len(ordered), _IDS_IN_ONE_READ):
                named = {kind: ordered[start : start + _IDS_IN_ONE_READ]}
                copies = await read_copies(core_session, **named)
                await add_copies(apps_session, schemas.Copies.model_validate(copies))
        # This ends only the savepoint of the session, and not the transaction of the caller.
        await apps_session.commit()
