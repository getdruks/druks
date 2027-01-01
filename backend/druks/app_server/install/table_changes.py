"""The changes of the tables of the apps in the apps database. Core checks the changes of the App
files, and runs them and the migrations of the Python apps with the login of the tables: no app
server changes a table. Core also moves the rows of an app from its own database, and makes the
backups of the tables."""

import asyncio
import json
from asyncio.subprocess import PIPE
from datetime import UTC, datetime

import psycopg
from psycopg.sql import SQL, Identifier, Literal
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy_encrypted_field.exceptions import SecretDecryptError
from sqlalchemy_encrypted_field.utils import decrypt, encrypt

from druks.app_server import constants, schemas
from druks.app_server.copies import add_or_update_copies, read_copies
from druks.database import encryption_keys
from druks.manifests.constants import LONGEST_NAME
from druks.manifests.exceptions import TableChangeError
from druks.manifests.tables import get_table_owner, list_python_tables
from druks.settings import list_disabled_apps

from .database import COPIED_TABLES, get_app_server_login_name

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


def _is_table_of_app(app: str, table: str, all_app_names: set[str]) -> bool:
    """Whether ``table`` has the name of a table of ``app``, and not of one of Druks or of
    another app of ``all_app_names``."""
    return get_table_owner(table, all_app_names) == app and table not in list_python_tables()


def check_table_changes(changes: list[dict], file_apps: list[str], all_app_names: set[str]) -> None:
    """Raise ``TableChangeError`` for a change that is not on a table of one of ``file_apps``, the
    apps with an App file, or whose SQL is not one statement of its kind on that table. The
    app server writes the SQL, and the app server runs the code of the apps. ``all_app_names`` holds
    each app of the installation, also one that is turned off."""
    for change in changes:
        table = change["table"]
        if change["app"] not in file_apps or not _is_table_of_app(
            change["app"], table, all_app_names
        ):
            raise TableChangeError(
                f"The app server asks for a change of the table '{table}', which is no table of "
                f"the App file '{change['app']}'. Druks changed no table. Read the code of "
                "the apps for what changes the tables of another app, and remove it."
            )
        if change["kind"] == "create_table" and len(change["sql"]) != 1:
            # Without its one CREATE TABLE, the table can be one that exists.
            raise TableChangeError(
                f"The app server asks for the new table '{table}' with {len(change['sql'])} "
                "statements in place of one. Druks changed no table. Run the same version of "
                "Druks in web and in the app server."
            )
        statements = [(change["kind"], statement) for statement in change["sql"]]
        statements += [("link", link["sql"]) for link in change.get("links", [])]
        for kind, statement in statements:
            starts = tuple(start.format(table=table) for start in _STARTS.get(kind, ()))
            if (
                not statement.startswith(starts)
                or any(mark in statement for mark in _REFUSED_IN_SQL)
                # Druks writes each statement on one line.
                or statement != " ".join(statement.split())
            ):
                raise TableChangeError(
                    f"The app server asks for a change of the table '{table}' that Druks does "
                    f"not run: {statement} Druks changed no table. Run the same version of "
                    "Druks in web and in the app server."
                )


async def examine_with_squawk(
    changes: list[dict], migration_statements: list[str]
) -> tuple[list[dict], list[str]]:
    """Give Squawk the SQL of ``changes``, which ``check_table_changes`` passed, and the
    ``migration_statements`` of the Python apps. Return the changes as core runs them, and a line
    for each finding. A change with a finding gets the kind ``change`` there, whatever kind the
    app server gave, so core backs up its table. A new table has no rows and no reader, so
    Squawk does not get its SQL. Raise ``TableChangeError`` when Squawk did not examine the
    SQL."""
    changes = [dict(change) for change in changes]
    examined = [
        (change, statement)
        for change in changes
        if change["kind"] != "create_table"
        for statement in change["sql"]
    ]
    examined += [(None, statement) for statement in migration_statements]
    if not examined:
        return changes, []
    script = "\n".join(f"{statement};" for _, statement in examined)
    # A comment of an author must not turn off a rule, which can also hide the findings of
    # another app.
    script = script.replace("squawk-ignore", "ignore")
    # The line of a finding names its statement. That of a migration can have many lines.
    owners = [number for number, (_, sql) in enumerate(examined) for _ in sql.split("\n")]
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
        change, statement = examined[owners[finding["line"]]]
        if change:
            change["kind"] = "change"
        lines.append(f"{' '.join(statement.split())}: {finding['rule_name']}: {finding['message']}")
    return changes, lines


async def apply_table_changes(
    core_connection: AsyncConnection,
    apps_connection: AsyncConnection,
    changes: list[dict],
    all_app_names: set[str],
) -> list[str]:
    """Run ``changes``, which ``check_table_changes`` passed, in the transaction of
    ``apps_connection`` that the caller holds. A failure there changes no table.

    ``apps_connection`` is a connection of the login of the tables, which is no superuser. The app
    server wrote the SQL. SQL can leave a role that its session took. So the session itself has
    only the rights of that login.

    A new table of an App file that has no table in the apps database yet, and that the core
    database has, gets its rows from there, with the accounts, the sign-ins and the files
    that they name. This moves an App file from web to the app server. The tables of core stay as
    they are, with each column that the file no longer has. ``all_app_names`` holds each app of
    the installation, and says which app a table belongs to.

    Before a change that is not one of ``SAFE_KINDS``, back up the table. Return the name
    of each backup.

    Raise ``TableChangeError`` when the database refuses a statement."""
    in_apps = set(
        await apps_connection.run_sync(lambda connection: inspect(connection).get_table_names())
    )
    in_core = set(
        await core_connection.run_sync(lambda connection: inspect(connection).get_table_names())
    )
    # A change that waits for a lock fails, and the install can run again.
    await apps_connection.execute(text("SET LOCAL lock_timeout = '5s'"))
    new_tables = [change for change in changes if change["kind"] == "create_table"]
    await _let_app_server_write_new_tables(apps_connection)
    await _run_statements(
        apps_connection, [statement for change in new_tables for statement in change["sql"]]
    )
    owners = {get_table_owner(table, all_app_names) for table in in_apps}
    moved_tables = [
        change
        for change in new_tables
        if change["table"] in in_core
        # An app with a table in the apps database moved before, and its new table is new.
        and change["app"] not in owners
    ]
    for change in moved_tables:
        await _copy_rows(core_connection, apps_connection, change)
    await _copy_linked_rows(core_connection, apps_connection, moved_tables)
    # Two records can link each other, so the links come after the rows.
    await _run_statements(
        apps_connection, [link["sql"] for change in new_tables for link in change["links"]]
    )
    backups = [
        await _back_up_table(apps_connection, table)
        for table in sorted(
            {change["table"] for change in changes if change["kind"] not in constants.SAFE_KINDS}
        )
    ]
    await _run_statements(
        apps_connection,
        [
            statement
            for change in changes
            if change["kind"] != "create_table"
            for statement in change["sql"]
        ],
    )
    return backups


async def read_core_revisions(core_connection: AsyncConnection) -> dict[str, str]:
    """The revision of the tables of each Python app that the core database has."""
    prefix = "alembic_version_"
    names = await core_connection.run_sync(lambda connection: inspect(connection).get_table_names())
    return {
        name.removeprefix(prefix): revision
        for name in names
        if name.startswith(prefix)
        and (revision := await core_connection.scalar(text(f'SELECT version_num FROM "{name}"')))
    }


async def list_apps_to_move(
    apps_connection: AsyncConnection, core_revisions: dict[str, str]
) -> set[str]:
    """The apps of ``core_revisions`` whose tables an install moves: the apps database has no
    version table of them. The app server runs no app that is turned off, so it moves none."""
    names = await apps_connection.run_sync(lambda connection: inspect(connection).get_table_names())
    moved = {app for app in core_revisions if f"alembic_version_{app}" not in names}
    return moved - list_disabled_apps()


async def apply_migrations(
    core_connection: AsyncConnection,
    apps_connection: AsyncConnection,
    migrations: list[dict],
    app_server_keys: str,
    apps_to_move: set[str],
    all_app_names: set[str],
) -> list[str]:
    """Run ``migrations``, which ``list_python_app_migrations`` wrote in the app server, in the
    transaction of ``apps_connection`` that the caller holds, and return the name of each backup.

    The author of the app wrote the SQL, and Druks trusts it: the login of the tables owns the
    tables of every app. Each new table of an app of ``apps_to_move`` gets its rows from core, with
    its encrypted columns under ``app_server_keys``, the keys of the app server. The tables of core
    stay as they are.

    The rows of core are not of the author. So raise ``TableChangeError`` when a new table of
    such an app is one of Druks or of another app. ``all_app_names`` holds each app of the
    installation, also one that is turned off."""
    await apps_connection.execute(text("SET LOCAL lock_timeout = '5s'"))
    await _let_app_server_write_new_tables(apps_connection)
    login = Identifier(get_app_server_login_name(apps_connection.engine.url.database))
    backups = []
    for migration in migrations:
        app = migration["app"]
        version_table = f"alembic_version_{app}"
        before = set(await _list_tables_in_link_order(apps_connection))
        await _run_statements(apps_connection, migration["new"])
        if app in apps_to_move:
            made = [
                table
                for table in await _list_tables_in_link_order(apps_connection)
                if table not in before and table != version_table
            ]
            for table in made:
                if not _is_table_of_app(app, table, all_app_names):
                    raise TableChangeError(
                        f"The migrations of the app {app} make the table '{table}', which has "
                        "the name of a table of Druks or of another app, or does not start with "
                        f"'{app}_'. Druks changed no table. Give the table another name in the "
                        "app and in the core database."
                    )
            await _move_rows_from_core(
                core_connection, apps_connection, made, migration["encrypted"], app_server_keys
            )
        elif migration["changes"]:
            backups += [
                await _back_up_table(apps_connection, table) for table in migration["tables"]
            ]
        await _run_statements(apps_connection, migration["changes"])
        version = Identifier(version_table)
        revoke = SQL("REVOKE INSERT, UPDATE, DELETE ON {version} FROM {login}")
        await apps_connection.exec_driver_sql(
            revoke.format(version=version, login=login).as_string()
        )
    return backups


async def _list_tables_in_link_order(apps_connection: AsyncConnection) -> list[str]:
    """The tables of the apps database, each one after the tables that it links."""
    found = await apps_connection.run_sync(
        lambda connection: inspect(connection).get_sorted_table_and_fkc_names()
    )
    return [table for table, _ in found if table]


async def _move_rows_from_core(
    core_connection: AsyncConnection,
    apps_connection: AsyncConnection,
    tables: list[str],
    encrypted_columns: list[list[str]],
    app_server_keys: str,
) -> None:
    """Copy the rows of ``tables`` from core, with the accounts, the sign-ins and the files
    that they name."""
    if not tables:
        return
    # A migration can write rows of its own, and core has them too.
    names = SQL(", ").join(Identifier(table) for table in tables)
    await apps_connection.exec_driver_sql(SQL("TRUNCATE {names}").format(names=names).as_string())
    moved = [
        {
            "table": table,
            "columns": await apps_connection.run_sync(
                lambda sync, table=table: [
                    column["name"]
                    for column in inspect(sync).get_columns(table)
                    # Postgres makes its values.
                    if "computed" not in column
                ]
            ),
            "links": [
                {"column": link["constrained_columns"][0], "target": link["referred_table"]}
                for link in await apps_connection.run_sync(
                    lambda sync, table=table: inspect(sync).get_foreign_keys(table)
                )
            ],
        }
        for table in tables
    ]
    await _copy_linked_rows(core_connection, apps_connection, moved)
    # Core ran the triggers of the app when it wrote these rows.
    await _switch_triggers(apps_connection, tables, "DISABLE")
    for change in moved:
        try:
            await _copy_rows(core_connection, apps_connection, change)
            for table, column in encrypted_columns:
                if table == change["table"] and column in change["columns"]:
                    await _encrypt_column_again(apps_connection, table, column, app_server_keys)
        except (psycopg.Error, SecretDecryptError) as error:
            raise TableChangeError(
                f"Druks did not move the rows of the table {change['table']} to the apps "
                f"database: {' '.join(str(error).split())}. Correct the rows in the core "
                "database, then run `druks apps install` again."
            ) from error
    # Postgres changes no table that has a check of a link ahead.
    await apps_connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await _switch_triggers(apps_connection, tables, "ENABLE")


async def _switch_triggers(apps_connection: AsyncConnection, tables: list[str], state: str) -> None:
    for table in tables:
        switch = SQL("ALTER TABLE {table} {state} TRIGGER USER")
        await apps_connection.exec_driver_sql(
            switch.format(table=Identifier(table), state=SQL(state)).as_string()
        )


async def _encrypt_column_again(
    apps_connection: AsyncConnection, table: str, column: str, app_server_keys: str
) -> None:
    """Encrypt ``column`` of ``table``, which has the values of core, with ``app_server_keys``."""
    name = f"{table}.{column}"
    names = {"table": Identifier(table), "column": Identifier(column)}
    read = SQL("SELECT ctid::text, {column} FROM {table} WHERE {column} <> ''").format(**names)
    rows = (await apps_connection.exec_driver_sql(read.as_string())).all()
    values = [(row, decrypt(bytes(value), name)) for row, value in rows]
    write = SQL("UPDATE {table} SET {column} = ").format(**names).as_string()
    token = encryption_keys.set(app_server_keys)
    try:
        for row, value in values:
            await apps_connection.execute(
                text(f"{write} :value WHERE ctid = CAST(:row AS tid)"),
                {"value": encrypt(value, name), "row": row},
            )
    finally:
        encryption_keys.reset(token)


async def _back_up_table(apps_connection: AsyncConnection, table: str) -> str:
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
    await _run_statements(apps_connection, [statement.as_string() for statement in statements])
    found = await apps_connection.scalars(
        text(
            "SELECT relname FROM pg_class WHERE relnamespace = to_regnamespace(:schema)"
            " AND obj_description(oid, 'pg_class') = :table ORDER BY relname DESC"
        ),
        {"schema": constants.BACKUP_SCHEMA, "table": table},
    )
    kept = [SQL(".").join([schema, Identifier(backup)]) for backup in found.all()]
    await _run_statements(
        apps_connection,
        [
            SQL("DROP TABLE {backup}").format(backup=backup).as_string()
            for backup in kept[constants.BACKUPS_KEPT :]
        ],
    )
    return f"{constants.BACKUP_SCHEMA}.{name}"


async def _run_statements(apps_connection: AsyncConnection, statements: list[str]) -> None:
    """Run SQL that the app server wrote, or that backs up a table before it."""
    for statement in statements:
        try:
            # The driver reads a percent sign as the start of a parameter.
            await apps_connection.exec_driver_sql(statement.replace("%", "%%"))
        except DBAPIError as error:
            raise TableChangeError(
                "Druks did not change the tables of the apps: "
                f"{' '.join(str(error.orig).split())}. Change the App file, the migration or the "
                "rows that do not fit, then run `druks apps install` again."
            ) from error


async def _let_app_server_write_new_tables(apps_connection: AsyncConnection) -> None:
    """Give the login of the app server its rights on each table and each sequence that the login of
    the tables makes from now on."""
    login = Identifier(get_app_server_login_name(apps_connection.engine.url.database))
    grants = [
        SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT {grant} TO {login}")
        .format(grant=SQL(grant), login=login)
        .as_string()
        for grant in ("SELECT, INSERT, UPDATE, DELETE ON TABLES", "USAGE ON SEQUENCES")
    ]
    await _run_statements(apps_connection, grants)


async def _copy_rows(
    core_connection: AsyncConnection, apps_connection: AsyncConnection, new_table: dict
) -> None:
    """Copy each row of ``new_table`` from core, in each column that both
    tables have. Postgres writes the rows, so no value changes on the way. Then let the next
    row take the id that it would take in core. A run names its row by the id, so the id of
    a removed row would show the runs of that row."""
    table = new_table["table"]
    in_core = await core_connection.run_sync(
        lambda connection: [column["name"] for column in inspect(connection).get_columns(table)]
    )
    names = {
        "table": Identifier(table),
        "columns": SQL(", ").join(
            Identifier(column) for column in new_table["columns"] if column in in_core
        ),
    }
    source = (await core_connection.get_raw_connection()).driver_connection
    target = (await apps_connection.get_raw_connection()).driver_connection
    async with (
        source.cursor() as reader,
        target.cursor() as writer,
        reader.copy(SQL("COPY {table} ({columns}) TO STDOUT").format(**names)) as rows,
        writer.copy(SQL("COPY {table} ({columns}) FROM STDIN").format(**names)) as copied,
    ):
        async for data in rows:
            await copied.write(data)
    find_sequence = text("SELECT pg_get_serial_sequence(quote_ident(:table), :column)")
    for column in new_table["columns"]:
        named = {"table": table, "column": column}
        if column in in_core and (name := await core_connection.scalar(find_sequence, named)):
            last = (
                await core_connection.execute(text(f"SELECT last_value, is_called FROM {name}"))
            ).one()
            await apps_connection.execute(
                text(
                    "SELECT setval("
                    "pg_get_serial_sequence(quote_ident(:table), :column), :value, :called)"
                ),
                named | {"value": last.last_value, "called": last.is_called},
            )


async def _copy_linked_rows(
    core_connection: AsyncConnection, apps_connection: AsyncConnection, moved_tables: list[dict]
) -> None:
    """Copy the accounts, the sign-ins and the files that the rows of ``moved_tables`` name.
    The order is that of ``add_or_update_copies``, so that the move and a request do not block each
    other for good."""
    async with (
        AsyncSession(core_connection) as core_session,
        AsyncSession(apps_connection) as apps_session,
    ):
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
                await add_or_update_copies(apps_session, schemas.Copies.model_validate(copies))
        # This ends only the savepoint of the session, and not the transaction of the caller.
        await apps_session.commit()
