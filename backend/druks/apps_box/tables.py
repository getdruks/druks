"""The tables of an App file in the apps database."""

from psycopg.sql import SQL, Identifier
from sqlalchemy import Connection, String, Table, inspect, select, text, type_coerce
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.schema import AddConstraint, CreateTable

from druks.apps import App
from druks.manifests.exceptions import TableMismatchError
from druks.manifests.tables import change_file_tables, get_records, list_table_changes
from druks.models import Base

from . import schemas
from .copies import add_copies, read_copies

# The argument of ``read_copies`` for each table of core that a row of an App file can link.
_COPIED_TABLES = {"accounts": "accounts", "vault": "sign_ins", "files": "files"}
# Postgres takes at most 65535 values in one statement.
_IDS_IN_ONE_READ = 1000


async def bring_file_tables(core: AsyncConnection, apps: AsyncConnection, app: type[App]) -> None:
    """Bring the tables of the App file ``app`` to the apps database. When only the core
    database has them, move them with their rows, and keep the tables of core as they are.
    Else change the tables in the apps database to fit the file, as ``druks init-db`` does.

    The caller holds the transaction of ``apps``, so a failure changes nothing. The caller
    stops the writes of the app first: a later row of core stays only there. Raise
    ``TableMismatchError`` when the tables of core do not match the file, and
    ``TableChangeError`` when ``druks init-db`` refuses to change them."""
    tables = [Base.metadata.tables[name] for name in get_records(app)]
    if await apps.run_sync(_has_any, tables) or not await core.run_sync(_has_any, tables):
        await apps.run_sync(change_file_tables, app)
        return
    await core.run_sync(_check_match, app)
    # Two records can link each other, so the links come after the rows.
    for table in tables:
        await apps.execute(CreateTable(table, include_foreign_key_constraints=[]))
    for table in tables:
        await _copy_rows(core, apps, table)
        await _continue_ids(core, apps, table)
    # Each request of the box that names one of these rows waits for the end of the move.
    await _copy_linked_rows(core, apps, tables)
    for table in tables:
        for link in table.foreign_key_constraints:
            # Else the next CREATE TABLE of this table has no links.
            await apps.execute(AddConstraint(link, isolate_from_table=False))


def _has_any(connection: Connection, tables: list[Table]) -> bool:
    in_database = inspect(connection).get_table_names()
    return any(table.name in in_database for table in tables)


def _check_match(core: Connection, app: type[App]) -> None:
    new_tables, changes, _, differences = list_table_changes(core, app)
    if new_tables or changes:
        raise TableMismatchError(
            f"Druks did not move the tables of the App file '{app.name}' to the apps "
            "database, because they do not match the file. `druks init-db` would "
            f"{'; '.join(differences)}. Run `druks init-db`, then move the tables again."
        )


async def _copy_linked_rows(
    core: AsyncConnection, apps: AsyncConnection, tables: list[Table]
) -> None:
    """Copy the accounts, the sign-ins and the files that the rows of ``tables`` name, in the
    order of ``add_copies``, so that the move and a request do not block each other for good."""
    async with AsyncSession(core) as core_session, AsyncSession(apps) as apps_session:
        for linked, kind in _COPIED_TABLES.items():
            ids = set()
            for table in tables:
                for link in table.foreign_keys:
                    if link.column.table.name == linked:
                        # A ``file`` column reads as a ``File``, and the copy needs its id.
                        id_ = type_coerce(link.parent, String)
                        statement = select(id_).where(id_.is_not(None)).distinct()
                        ids.update(await core_session.scalars(statement))
            ordered = sorted(ids)
            for start in range(0, len(ordered), _IDS_IN_ONE_READ):
                named = {kind: ordered[start : start + _IDS_IN_ONE_READ]}
                copies = await read_copies(core_session, **named)
                await add_copies(apps_session, schemas.Copies.model_validate(copies))
        # This ends only the savepoint of the session, and not the transaction of the caller.
        await apps_session.commit()


async def _copy_rows(core: AsyncConnection, apps: AsyncConnection, table: Table) -> None:
    """Copy each row as Postgres writes it, so that no value changes on the way."""
    names = {
        "table": Identifier(table.name),
        "columns": SQL(", ").join(Identifier(column.name) for column in table.columns),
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


async def _continue_ids(core: AsyncConnection, apps: AsyncConnection, table: Table) -> None:
    """Let the next row take the id that it would take in core. A run names its row by the
    id, so the id of a removed row would show the runs of that row."""
    find_sequence = text("SELECT pg_get_serial_sequence(quote_ident(:table), 'id')")
    name = await core.scalar(find_sequence, {"table": table.name})
    last = (await core.execute(text(f"SELECT last_value, is_called FROM {name}"))).one()
    await apps.execute(
        text("SELECT setval(pg_get_serial_sequence(quote_ident(:table), 'id'), :value, :called)"),
        {"table": table.name, "value": last.last_value, "called": last.is_called},
    )
