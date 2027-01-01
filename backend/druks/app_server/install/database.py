"""The database of the app server, and the login that the app server opens it with. Both are on the
server of the core database."""

import hashlib
import hmac
import logging

from psycopg.errors import InsufficientPrivilege
from psycopg.sql import SQL, Identifier, Literal
from sqlalchemy import URL, Connection, Engine, make_url, text
from sqlalchemy.exc import ProgrammingError

from druks.app_server.constants import BACKUP_SCHEMA
from druks.settings import Settings

logger = logging.getLogger(__name__)

DRUKBOX_DATABASE = "drukbox"
# Each password that Druks derives from the secrets key has a label of its own. A change of
# this one changes the password of each installation.
_APP_SERVER_PASSWORD_LABEL = b"druks-app-server-login-v1"
_TABLES_PASSWORD_LABEL = b"druks-apps-tables-login-v1"
# The tables of the apps database that copy rows of core, which a row of an app can link.
# Each has the argument of ``copies.read_copies`` for its rows.
COPIED_TABLES = {"accounts": "account_ids", "vault": "sign_in_ids", "files": "file_ids"}

_LIST_OPEN_DATABASES = text(
    "SELECT datname FROM pg_database"
    " WHERE datname IN (current_database(), :drukbox) AND EXISTS ("
    "SELECT FROM aclexplode(coalesce(datacl, acldefault('d', datdba)))"
    " WHERE grantee = 0 AND privilege_type = 'CONNECT')"
)


def get_app_server_login_name(database: str) -> str:
    """The login of the app server for ``database``. Two installations on one server name two
    databases, so each gets a login of its own."""
    return f"{database}_server"


def get_tables_login_name(database: str) -> str:
    """The login that owns the tables of the apps in ``database``. Core runs the SQL of an app
    server with a connection of this login. It is no superuser, and has no right on a table of
    core but the copies that a row of an app links."""
    return f"{database}_tables"


def derive_secret(settings: Settings, label: bytes) -> str:
    """The secret that the first key of these settings gives for ``label``."""
    first_key = settings.secrets_key.get_secret_value().split(",")[0].strip()
    return hmac.new(first_key.encode(), label, hashlib.sha256).hexdigest()


def get_app_server_password(settings: Settings) -> str:
    return derive_secret(settings, _APP_SERVER_PASSWORD_LABEL)


def get_tables_login_url(settings: Settings) -> URL:
    """The address of the apps database with the login of the tables, as web dials it."""
    url = make_url(settings.apps_database_url.get_secret_value())
    return url.set(
        username=get_tables_login_name(url.database),
        password=derive_secret(settings, _TABLES_PASSWORD_LABEL),
    )


def create_apps_database(core_engine: Engine, apps_engine: Engine) -> bool:
    """Make the database of ``apps_engine`` and the login of the app server, and give the login its
    rights. False when the login of ``core_engine`` is not permitted to make them."""
    database = apps_engine.url.database
    login = get_app_server_login_name(database)
    tables = get_tables_login_name(database)
    names = {
        "database": Identifier(database),
        "login": Identifier(login),
        "tables": Identifier(tables),
    }
    # CREATE DATABASE runs in no transaction.
    with core_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            if not connection.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :login"), {"login": login}
            ):
                _execute(connection, "CREATE ROLE {login} LOGIN", **names)
            if not connection.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :login"), {"login": tables}
            ):
                _execute(connection, "CREATE ROLE {tables} LOGIN", **names)
            if not connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :database"), {"database": database}
            ):
                _execute(connection, "CREATE DATABASE {database}", **names)
            # An administrator can have made the database. Only its owner makes tables there.
            _execute(connection, "ALTER DATABASE {database} OWNER TO CURRENT_USER", **names)
            _execute(connection, "REVOKE ALL ON DATABASE {database} FROM PUBLIC", **names)
            _execute(
                connection, "GRANT CONNECT ON DATABASE {database} TO {login}, {tables}", **names
            )
        except ProgrammingError as error:
            if error.orig.sqlstate != InsufficientPrivilege.sqlstate:
                raise
            logger.warning(
                "Druks has no apps database, because its login cannot make %(database)s, "
                "%(login)s and %(tables)s: %(error)s. "
                "Run this SQL as an administrator of the server: "
                'ALTER ROLE "%(core)s" CREATEDB CREATEROLE; If the database exists, also run: '
                'ALTER DATABASE "%(database)s" OWNER TO "%(core)s"; Then run the installer again.',
                {
                    "database": database,
                    "login": login,
                    "tables": tables,
                    "error": error.orig,
                    "core": connection.scalar(text("SELECT current_user")),
                },
            )
            return False
        _close_core_databases(connection)
    with apps_engine.begin() as connection:
        # The login of the tables makes the tables of the apps.
        _execute(connection, "GRANT CREATE, USAGE ON SCHEMA public TO {tables}", **names)
        # That login also makes the backups of the tables that an install changes. The login
        # of the app server has no right in their schema.
        backup = Identifier(BACKUP_SCHEMA)
        _execute(connection, "CREATE SCHEMA IF NOT EXISTS {backup}", backup=backup)
        _execute(
            connection,
            "GRANT CREATE, USAGE ON SCHEMA {backup} TO {tables}",
            backup=backup,
            tables=names["tables"],
        )
        # These hold for each table and sequence that the login of core makes later.
        _execute(
            connection,
            "ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {login}",
            **names,
        )
        _execute(
            connection, "ALTER DEFAULT PRIVILEGES GRANT USAGE ON SEQUENCES TO {login}", **names
        )
    return True


def _close_core_databases(connection: Connection) -> None:
    """Postgres lets each login connect to each database, and the app server may open only its
    own."""
    drukbox = {"drukbox": DRUKBOX_DATABASE}
    for database in connection.scalars(_LIST_OPEN_DATABASES, drukbox).all():
        _execute(
            connection,
            "REVOKE CONNECT ON DATABASE {database} FROM PUBLIC",
            database=Identifier(database),
        )
    # Postgres answers a REVOKE of a login that does not own the database with a warning.
    for database in connection.scalars(_LIST_OPEN_DATABASES, drukbox):
        logger.warning(
            "The login of the app server can connect to the database %s. Run this SQL as its "
            'owner: REVOKE CONNECT ON DATABASE "%s" FROM PUBLIC;',
            database,
            database,
        )


def revoke_app_server_rights(apps_engine: Engine, table: str) -> None:
    """Take from the login of the app server each right on ``table``."""
    with apps_engine.begin() as connection:
        _execute(
            connection,
            "REVOKE ALL ON {table} FROM {login}",
            table=Identifier(table),
            login=Identifier(get_app_server_login_name(apps_engine.url.database)),
        )


def let_tables_login_write_copies(apps_engine: Engine) -> None:
    """Let the login of the tables link the copies of the rows of core, and write them: the
    move of an app brings the accounts, the sign-ins and the files that its rows name.
    The app server writes these copies too, so this gives the SQL of an app server no right that
    the app server does not have."""
    with apps_engine.begin() as connection:
        for table in COPIED_TABLES:
            _execute(
                connection,
                "GRANT SELECT, INSERT, UPDATE, REFERENCES ON {table} TO {tables}",
                table=Identifier(table),
                tables=Identifier(get_tables_login_name(apps_engine.url.database)),
            )


def set_app_server_password(connection: Connection, settings: Settings) -> bool:
    """Give the login of the app server the password of these settings. False when the server has no
    such login, or the login of core is not permitted to change it."""
    url = make_url(settings.apps_database_url.get_secret_value())
    return _set_password(
        connection, get_app_server_login_name(url.database), get_app_server_password(settings)
    )


def set_tables_password(connection: Connection, settings: Settings) -> bool:
    """Give the login of the tables the password of these settings, as
    ``set_app_server_password`` does for the login of the app server."""
    url = get_tables_login_url(settings)
    return _set_password(connection, url.username, url.password)


def _set_password(connection: Connection, login: str, password: str) -> bool:
    if connection.scalar(
        text(
            "SELECT (core.rolsuper OR core.rolcreaterole)"
            " AND pg_has_role(core.oid, app_server.oid, 'MEMBER WITH ADMIN OPTION')"
            " FROM pg_roles core, pg_roles app_server"
            " WHERE core.rolname = current_user AND app_server.rolname = :login"
        ),
        {"login": login},
    ):
        # The log of Postgres can hold each statement, so it gets no plain password.
        verifier = connection.connection.driver_connection.pgconn.encrypt_password(
            password.encode(), login.encode(), b"scram-sha-256"
        )
        _execute(
            connection,
            "ALTER ROLE {login} PASSWORD {verifier}",
            login=Identifier(login),
            verifier=Literal(verifier.decode()),
        )
        return True
    return False


def _execute(connection: Connection, statement: str, **names: Identifier | Literal) -> None:
    connection.exec_driver_sql(SQL(statement).format(**names).as_string())
