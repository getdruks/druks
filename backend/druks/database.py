from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, create_engine
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy_encrypted_field import configure

from druks.app_server.install.database import (
    create_apps_database,
    let_tables_login_write_copies,
    revoke_app_server_rights,
)
from druks.db import db_session
from druks.models import Base
from druks.registry import get_app, iter_apps
from druks.settings import get_settings
from druks.tracing import instrument_engine

if TYPE_CHECKING:
    from druks.apps import App

_ALEMBIC_INI = Path(__file__).resolve().parent / "alembic.ini"
_MIGRATION_SUPPORT_ONLY = "migration_support_only"


def run_migrations(database_url: str, apps_database_url: str) -> None:
    """Bring the schema to head — the migrate container's job (``druks
    init-db``). Core first, then each installed app's own migrations: an
    external app owns an independent history, so this order is the contract,
    not a cross-repo revision link. Production schema is owned by Alembic. The
    tables of the App files come last, in one transaction. Without the rights to make
    the apps database, Druks has none, and its history does not run."""
    from druks.manifests.tables import change_file_tables

    core = create_engine_from_url(database_url)
    apps = create_engine_from_url(apps_database_url)
    for _, _, config in list_migration_histories(database_url):
        command.upgrade(config, "head")
    if create_apps_database(core, apps):
        _, version_table, config = get_app_server_history(apps_database_url)
        command.upgrade(config, "head")
        revoke_app_server_rights(apps, version_table)
        let_tables_login_write_copies(apps)
    # With an app server, an install makes and changes these tables in the apps database.
    if get_settings().app_server_image:
        return
    with core.begin() as connection:
        for app in iter_apps():
            if app.manifest:
                change_file_tables(connection, app)


def list_migration_histories(database_url: str):
    """The history of core and of each installed app: its app (None for core), version table,
    config."""
    core = Config(str(_ALEMBIC_INI))
    core.set_main_option("sqlalchemy.url", database_url)
    histories = [(None, "alembic_version", core)]
    for app in iter_apps():
        if migrations_dir := app.migrations_dir():
            config = Config(str(_ALEMBIC_INI))
            config.set_main_option("version_locations", str(migrations_dir / "versions"))
            config.set_main_option("sqlalchemy.url", database_url)
            version_table = f"alembic_version_{app.name}"
            config.attributes["version_table"] = version_table
            histories.append((app.name, version_table, config))
    return histories


def get_app_server_history(apps_database_url: str):
    """The history of the apps database, in the shape of ``list_migration_histories``."""
    versions = Path(__file__).resolve().parent / "app_server" / "migrations" / "versions"
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("version_locations", str(versions))
    config.set_main_option("sqlalchemy.url", apps_database_url)
    version_table = "alembic_version_app_server"
    config.attributes["version_table"] = version_table
    return "app_server", version_table, config


def make_app_migration(app_name: str, message: str, database_url: str) -> None:
    """Autogenerate a revision for one installed app into its own ``versions/``,
    diffing the tables that the app's package declares against the live DB. The dev DB must be
    at the app's head first (``druks init-db``) — Alembic diffs models against the
    database, not migration state."""
    from druks.apps.loader import import_app_models

    import_app_models()
    app = get_app(app_name)
    if app.builtin or not app.prefix_tables:
        raise ValueError(
            f"The migrations of Druks hold the tables of the app {app_name!r}, so it has "
            "no migrations of its own. Change them with: uv run alembic -c "
            'backend/druks/alembic.ini revision --autogenerate -m "describe change" '
            "(docs/development.md, Database changes)."
        )
    package_dir = app.package_dir()
    if not package_dir:
        raise ValueError(f"app {app_name!r} ships no package to write migrations into")
    versions_dir = package_dir / "migrations" / "versions"

    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("version_locations", str(versions_dir))
    config.set_main_option("sqlalchemy.url", database_url)
    config.attributes["version_table"] = f"alembic_version_{app.name}"
    config.attributes["target_metadata"] = get_app_metadata(app)
    # The app's history reads in order: ``<name>_0001``, ``<name>_0002``, and so on.
    revision = f"{app.name}_{len(list(versions_dir.glob('*.py'))) + 1:04d}"
    command.revision(config, message=message, autogenerate=True, rev_id=revision)


def get_app_metadata(app: "type[App]") -> MetaData:
    """The tables of the models of ``app``, as copies for Alembic to compare with the
    database. Each table of Druks that they link rides along, marked support-only."""
    from druks.files import models  # noqa: F401  # the files table joins Base.metadata

    # A table belongs to the app whose package defines its model, and so does the
    # secondary table of each of its relationships. The name does not tell the owner:
    # the apps 'x' and 'x_more' can both name a table 'x_more_note'.
    owned = []
    for mapper in Base.registry.mappers:
        # A class that a new load replaced keeps its mapper until Python collects it,
        # and the metadata holds its table no more.
        if (
            f"{mapper.class_.__module__}.".startswith(f"{app.package}.")
            and Base.metadata.tables.get(mapper.local_table.key) is mapper.local_table
        ):
            for table in [mapper.local_table, *(link.secondary for link in mapper.relationships)]:
                # A relationship without a secondary gives None, and a table has no
                # truth value.
                # ast-grep-ignore: rule-2
                if table is not None and table not in owned:
                    owned.append(table)
    # FileField points at the platform files table, a table of the app can point at
    # another table of Druks, and those tables point at others. They all ride along so
    # every foreign key resolves; include_object keeps each of them out of the app's
    # own diff.
    linked = [*owned, Base.metadata.tables["files"]]
    for table in linked:
        for key in table.foreign_key_constraints:
            if key.referred_table not in linked:
                linked.append(key.referred_table)
    scoped = MetaData()
    for table in owned:
        table.to_metadata(scoped)
    for table in linked[len(owned) :]:
        table.to_metadata(scoped).info[_MIGRATION_SUPPORT_ONLY] = True
    return scoped


# The keys for the encrypted columns in place of those of the settings, while core writes the
# rows of an app for the app server.
encryption_keys = ContextVar("encryption_keys", default="")
# Every encrypted column reads its keys from the settings at each use. The
# HKDF info predates the library and must never change: stored rows carry it.
configure(
    lambda: encryption_keys.get() or get_settings().secrets_key.get_secret_value(),
    info=b"druks-secrets-v1",
)


def create_engine_from_url(database_url: str):
    # Synchronous engine for one-shot processes outside the event loop: the
    # migrate step's seeding, the test harness's schema setup. The running app
    # uses create_async_engine_from_url.
    return create_engine(database_url, pool_pre_ping=True)


def create_async_engine_from_url(database_url: str):
    # The app's engine: one transaction per request/task, committed at the
    # lifecycle boundary (the API session dependency, the step session) so a
    # failed unit of work rolls back instead of leaving partial writes. Model
    # methods ``flush()``; the boundary commits. A checkout wait suspends the
    # task, so exhaustion is backpressure — the low pool_timeout still bounds
    # it. The pool serves every concurrent run's steps plus request handling
    # at once: a modest steady pool, with overflow doing the burst work —
    # overflow connections open on demand and close on return, so the ceiling
    # is high while idle cost is not.
    settings = get_settings()
    engine = create_async_engine(
        database_url,
        pool_pre_ping=True,
        pool_timeout=5,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
    )
    instrument_engine(engine)
    return engine


def get_session(engine, class_: type[AsyncSession] = AsyncSession) -> AsyncSession:
    return class_(engine, autoflush=True, expire_on_commit=False)


def configure_session(engine) -> None:
    db_session.session_factory.configure(bind=engine)


@asynccontextmanager
async def session_scope(
    engine=None, class_: type[AsyncSession] = AsyncSession
) -> AsyncIterator[AsyncSession]:
    """Bind a fresh DB session to ``db_session`` for the block — a ``class_`` on
    ``engine``, else the configured one — commit on success, roll back on error,
    restore the prior binding. A plain session is one transaction per request,
    and per unit of work outside one: an auth middleware, a stream's per-poll
    snapshot, launch's schedule reconcile."""
    # A block nested in a request (a websocket handler's operator check) and
    # the test client on the caller's task find their own session back after.
    previous = db_session() if db_session.registry.has() else None
    session = get_session(engine, class_) if engine else db_session.session_factory()
    db_session.registry.set(session)
    try:
        yield session
    except BaseException:
        await session.rollback()
        raise
    else:
        await session.commit()
    finally:
        await session.close()
        if previous:
            db_session.registry.set(previous)
        else:
            db_session.registry.clear()
