"""The apps database and the login of the app server, on a server where core is no superuser."""

import base64
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from druks import database as druks_database
from druks import doctor
from druks.app_server.exceptions import AppsDatabaseError
from druks.app_server.install import database
from druks.app_server.install.database import (
    create_apps_database,
    get_app_server_password,
    get_tables_login_url,
    set_app_server_password,
    set_tables_password,
)
from druks.app_server.install.secrets import let_app_server_open_database
from druks.app_server.models import AppsBase
from druks.database import create_engine_from_url, run_migrations
from druks.manifests import tables
from druks.settings import Settings
from druks.testing import TEST_DATABASE_URL, make_settings, worker_name
from sqlalchemy import NullPool, inspect, make_url, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

CORE = worker_name("app_server_test_core")
APPS = worker_name("app_server_test_apps")
APP_SERVER = f"{APPS}_server"
# The tables with copies of the rows of core.
COPIED = ("accounts", "vault", "files")
KEYS = [base64.b64encode(bytes([number]) * 32).decode() for number in (1, 2)]


@pytest.fixture
def server(monkeypatch) -> Iterator[SimpleNamespace]:
    """A core database whose owner can make databases and roles. ``admin`` is a connection of
    the superuser."""
    monkeypatch.setattr(database, "DRUKBOX_DATABASE", worker_name("box_test_drukbox"))
    engine = create_engine_from_url(TEST_DATABASE_URL)
    drops = [
        f"DROP DATABASE IF EXISTS {APPS} WITH (FORCE)",
        f"DROP DATABASE IF EXISTS {CORE} WITH (FORCE)",
        f"DROP ROLE IF EXISTS {APP_SERVER}",
        # The role of the tables of the apps, which the login of core makes.
        f"DROP ROLE IF EXISTS {APPS}_tables",
        f"DROP ROLE IF EXISTS {CORE}",
    ]
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        for statement in [
            *drops,
            f"CREATE ROLE {CORE} LOGIN CREATEDB CREATEROLE PASSWORD 'core'",
            f"CREATE DATABASE {CORE} OWNER {CORE}",
        ]:
            admin.exec_driver_sql(statement)
        url = make_url(TEST_DATABASE_URL).set(username=CORE, password="core", database=CORE)
        yield SimpleNamespace(admin=admin, url=url)
        for statement in drops:
            admin.exec_driver_sql(statement)
    engine.dispose()


def _settings(tmp_path: Path, server: SimpleNamespace, **overrides) -> Settings:
    return make_settings(
        tmp_path,
        **{
            "database_url": server.url.render_as_string(hide_password=False),
            "apps_database_url": server.url.set(database=APPS).render_as_string(
                hide_password=False
            ),
            "secrets_key": KEYS[0],
        }
        | overrides,
    )


def _engines(settings: Settings) -> tuple:
    return (
        create_engine_from_url(settings.database_url.get_secret_value()),
        create_engine_from_url(settings.apps_database_url.get_secret_value()),
    )


def _migrate(settings: Settings) -> None:
    run_migrations(
        settings.database_url.get_secret_value(), settings.apps_database_url.get_secret_value()
    )


async def _start_web(settings: Settings) -> None:
    core = create_async_engine(settings.database_url.get_secret_value(), poolclass=NullPool)
    async with core.begin() as connection:
        await connection.run_sync(set_app_server_password, settings)
        await connection.run_sync(set_tables_password, settings)


def _connect_app_server(server: SimpleNamespace, settings: Settings, name: str = APPS):
    url = server.url.set(
        username=APP_SERVER, password=get_app_server_password(settings), database=name
    )
    return create_engine_from_url(url).connect()


async def test_the_app_server_changes_rows_of_the_apps_database_and_nothing_else(
    tmp_path, server
) -> None:
    settings = _settings(tmp_path, server)
    # An upgrade runs druks init-db again.
    for _ in range(2):
        _migrate(settings)
    await _start_web(settings)

    _, apps = _engines(settings)
    with apps.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE later (id serial PRIMARY KEY)")
    with _connect_app_server(server, settings) as app_server:
        app_server.exec_driver_sql(
            "INSERT INTO druks_receipts (run_id, position, name, result) VALUES ('r', 0, 'x', '1')"
        )
        app_server.exec_driver_sql("INSERT INTO later DEFAULT VALUES")
        app_server.commit()
        for statement in (
            "CREATE TABLE of_the_app_server (id int)",
            "UPDATE alembic_version_app_server SET version_num = 'x'",
            "SELECT * FROM druks_backup.notes_note_1",
        ):
            with pytest.raises(ProgrammingError, match="permission denied"):
                app_server.exec_driver_sql(statement)
            app_server.rollback()
    with pytest.raises(OperationalError, match="permission denied for database"):
        _connect_app_server(server, settings, CORE)

    result = next(
        result
        for result in await doctor.check_migrations(settings)
        if result.name == "app_server:migrations"
    )
    assert result.ok
    assert "at head" in result.detail
    with apps.connect() as connection:
        connection.exec_driver_sql("DROP TABLE later")
        context = MigrationContext.configure(
            connection,
            opts={
                "version_table": "alembic_version_app_server",
                "include_name": lambda name, kind, _: kind != "table" or name not in COPIED,
            },
        )
        assert not compare_metadata(context, AppsBase.metadata)
    apps.dispose()


async def test_the_copied_tables_have_the_columns_of_core(tmp_path, server) -> None:
    settings = _settings(tmp_path, server)
    _migrate(settings)
    core, apps = _engines(settings)

    def list_columns(engine) -> dict[str, dict[str, str]]:
        inspector = inspect(engine)
        return {
            table: {
                column["name"]: column["type"].compile(engine.dialect)
                for column in inspector.get_columns(table)
            }
            for table in COPIED
        }

    try:
        # A new column of core needs a migration of the apps database.
        assert list_columns(apps) == list_columns(core)
    finally:
        core.dispose()
        apps.dispose()


async def test_init_db_finishes_without_the_rights_to_make_the_apps_database(
    tmp_path, server, caplog
) -> None:
    server.admin.exec_driver_sql(f"ALTER ROLE {CORE} NOCREATEDB NOCREATEROLE")
    settings = _settings(tmp_path, server)

    _migrate(settings)
    await _start_web(settings)

    assert f'ALTER ROLE "{CORE}" CREATEDB CREATEROLE;' in caplog.text
    core, _ = _engines(settings)
    with core.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM alembic_version"))
    core.dispose()


async def test_a_new_first_key_changes_the_password_at_the_start_of_web(tmp_path, server) -> None:
    old = _settings(tmp_path, server)
    assert create_apps_database(*_engines(old))
    await _start_web(old)
    new = _settings(tmp_path, server, secrets_key=f"{KEYS[1]},{KEYS[0]}")

    await _start_web(new)

    _connect_app_server(server, new).close()
    # A later removal of the old key keeps the password.
    alone = _settings(tmp_path, server, secrets_key=KEYS[1])
    assert get_app_server_password(new) == get_app_server_password(alone)
    with pytest.raises(OperationalError, match="password authentication failed"):
        _connect_app_server(server, old)


async def test_web_starts_when_another_login_made_the_login_of_the_app_server(
    tmp_path, server
) -> None:
    server.admin.exec_driver_sql(f"CREATE ROLE {APP_SERVER} LOGIN PASSWORD 'theirs'")
    settings = _settings(tmp_path, server)

    await _start_web(settings)

    with pytest.raises(OperationalError, match="password authentication failed"):
        create_engine_from_url(
            server.url.set(username=APP_SERVER, password=get_app_server_password(settings))
        ).connect()


def test_a_core_database_of_another_owner_logs_the_sql_that_closes_it(
    tmp_path, server, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    server.admin.exec_driver_sql(f"ALTER DATABASE {CORE} OWNER TO CURRENT_USER")

    assert create_apps_database(*_engines(_settings(tmp_path, server)))

    assert f'REVOKE CONNECT ON DATABASE "{CORE}" FROM PUBLIC;' in caplog.text


def test_init_db_finishes_when_another_login_owns_the_apps_database(
    tmp_path, server, caplog
) -> None:
    server.admin.exec_driver_sql(f"CREATE DATABASE {APPS}")

    _migrate(_settings(tmp_path, server))

    assert f'ALTER DATABASE "{APPS}" OWNER TO "{CORE}";' in caplog.text


def test_the_app_server_opens_its_database_after_the_sql_that_the_refusal_gives(
    tmp_path, server
) -> None:
    server.admin.exec_driver_sql(f"CREATE ROLE {APP_SERVER} LOGIN PASSWORD 'theirs'")
    settings = _settings(tmp_path, server)
    core, apps = _engines(settings)
    assert create_apps_database(core, apps)
    apps.dispose()

    with core.begin() as connection:
        with pytest.raises(AppsDatabaseError) as refused:
            let_app_server_open_database(connection, settings)
        _, _, sql = str(refused.value).partition("of the server: ")
        server.admin.exec_driver_sql(sql)
        let_app_server_open_database(connection, settings)
    core.dispose()

    _connect_app_server(server, settings).close()


def test_the_app_server_gets_no_apps_database_of_another_owner(tmp_path, server) -> None:
    server.admin.exec_driver_sql(f"CREATE DATABASE {APPS}")
    settings = _settings(tmp_path, server)
    core, apps = _engines(settings)
    assert not create_apps_database(core, apps)

    with core.connect() as connection, pytest.raises(AppsDatabaseError, match="installer again"):
        let_app_server_open_database(connection, settings)
    core.dispose()


async def test_the_login_of_the_tables_makes_tables_and_has_no_other_right(
    tmp_path, server
) -> None:
    settings = _settings(tmp_path, server)
    # An upgrade runs druks init-db again.
    for _ in range(2):
        _migrate(settings)
    await _start_web(settings)

    tables = create_engine_from_url(get_tables_login_url(settings).render_as_string(False))
    with tables.connect() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE notes_note (id serial PRIMARY KEY, owner varchar REFERENCES accounts)"
        )
        # An install backs up a table before it changes it.
        connection.exec_driver_sql("CREATE TABLE druks_backup.notes_note_1 AS TABLE notes_note")
        # The move of an App file writes the copies that its rows link.
        assert connection.exec_driver_sql(
            "SELECT has_table_privilege('accounts', 'INSERT'),"
            " has_table_privilege('vault', 'UPDATE'), has_table_privilege('files', 'INSERT')"
        ).one() == (True, True, True)
        connection.commit()
        for statement in (
            "SELECT run_id FROM druks_receipts",
            "DROP TABLE accounts",
            "UPDATE alembic_version_app_server SET version_num = 'x'",
            f"COPY notes_note TO PROGRAM 'cat > {tmp_path / 'rows'}'",
        ):
            with pytest.raises(ProgrammingError, match="permission denied|must be owner"):
                connection.exec_driver_sql(statement)
            connection.rollback()
    tables.dispose()
    login = get_tables_login_url(settings).username
    with pytest.raises(OperationalError, match="permission denied for database"):
        create_engine_from_url(
            server.url.set(username=login, password=get_tables_login_url(settings).password)
        ).connect()
    assert server.admin.exec_driver_sql(
        f"SELECT rolsuper, rolcreaterole FROM pg_roles WHERE rolname = '{login}'"
    ).one() == (False, False)


def test_init_db_leaves_the_tables_of_the_app_files_to_the_install_of_an_app_server(
    tmp_path, server, monkeypatch
) -> None:
    settings = _settings(tmp_path, server, DRUKS_APP_SERVER_IMAGE="the image of Druks")
    changed = []
    monkeypatch.setattr(tables, "change_file_tables", lambda *args: changed.append(args))
    app = SimpleNamespace(manifest="an App file", migrations_dir=lambda: None)
    monkeypatch.setattr(druks_database, "iter_apps", lambda: [app])

    monkeypatch.setattr(druks_database, "get_settings", lambda: settings)
    _migrate(settings)
    assert not changed

    monkeypatch.setattr(druks_database, "get_settings", lambda: _settings(tmp_path, server))
    _migrate(settings)
    assert len(changed) == 1
