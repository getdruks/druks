"""The step of an install that changes the tables: core asks the new app server for the changes,
checks them, and runs them in one transaction."""

import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import NullPool
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from druks.app_server.client import AppServerClient
from druks.app_server.exceptions import InstallError
from druks.durable import engine as durable_engine
from druks.manifests import spec
from druks.manifests.exceptions import TableChangeError
from druks.settings import get_settings

from . import secrets, table_changes
from .connection import connected_app_server
from .database import get_tables_login_url
from .datastructures import TablePlan

logger = logging.getLogger(__name__)


async def _list_table_changes(client: AppServerClient) -> tuple[dict[str, str], dict]:
    """The revisions of the tables in core, and the changes of the tables that the new app server
    of ``client`` lists. Raise ``InstallError`` when it refuses a change."""
    async with durable_engine.step_session() as session:
        core_revisions = await table_changes.read_core_revisions(await session.connection())
    listed = await client.list_table_changes(core_revisions)
    if listed["refusals"]:
        raise InstallError("\n".join(listed["refusals"]))
    for line in listed["kept"]:
        logger.info(line)
    return core_revisions, listed


async def _plan_table_changes(
    tables_engine: AsyncEngine,
    core_revisions: dict[str, str],
    listed: dict,
    checked_files: dict[Path, spec.Manifest],
    all_app_names: set[str],
    *,
    is_risk_confirmed: bool,
) -> TablePlan:
    """Check what ``_list_table_changes`` gave, and change no table. Refuse a change in which
    Squawk finds a risk, unless the operator confirmed it."""
    migrations = listed["migrations"]
    # The names of the apps come from the check of core, and not from the app server.
    table_changes.check_table_changes(
        listed["changes"],
        [file.name for file in checked_files.values() if file.kind == "App"],
        all_app_names,
    )
    apps_to_move = set()
    if migrations:
        async with tables_engine.connect() as apps_connection:
            apps_to_move = await table_changes.list_apps_to_move(apps_connection, core_revisions)
    changes, findings = await table_changes.examine_with_squawk(
        listed["changes"],
        # Core keeps the rows that an app brings from there, so no change of a move loses one.
        [
            statement
            for migration in migrations
            if migration["app"] not in apps_to_move
            for statement in migration["changes"]
        ],
    )
    if findings:
        found = "\n".join(findings)
        if not is_risk_confirmed:
            raise InstallError(
                f"Squawk found a risk in the changes of the tables:\n{found}\n"
                "Druks changed no table. To run these changes, run "
                "`druks apps install --confirm`."
            )
        logger.warning("The operator confirmed these findings of Squawk:\n%s", found)
    return TablePlan(
        changes=changes,
        migrations=migrations,
        core_revisions=core_revisions,
        apps_to_move=apps_to_move,
    )


@contextlib.asynccontextmanager
async def _run_table_plan(
    tables_engine: AsyncEngine, plan: TablePlan, all_app_names: set[str]
) -> AsyncIterator[list[str]]:
    """Run ``plan`` in one transaction, which commits when the block of the caller ends. Give the
    name of each backup that core made first."""
    if plan.changes or plan.migrations:
        async with (
            durable_engine.step_session() as session,
            tables_engine.begin() as apps_connection,
        ):
            core_connection = await session.connection()
            backups = await table_changes.apply_table_changes(
                core_connection, apps_connection, plan.changes, all_app_names
            )
            backups += await table_changes.apply_migrations(
                core_connection,
                apps_connection,
                plan.migrations,
                secrets.get_app_server_encryption_keys(get_settings()),
                plan.apps_to_move,
                # The app server can leave out the name of an app that has tables in core.
                all_app_names | plan.core_revisions.keys(),
            )
            yield backups
    else:
        yield []


@contextlib.asynccontextmanager
async def change_tables(
    client: AppServerClient,
    checked_files: dict[Path, spec.Manifest],
    all_app_names: set[str],
    *,
    is_risk_confirmed: bool,
) -> AsyncIterator[dict]:
    """Run the changes of the tables that the new app server of ``client`` lists for the App files
    of ``checked_files`` and the migrations of the Python apps, in one transaction of the apps
    database. Give their SQL and the backups of the tables that core made first.
    ``all_app_names`` holds each app of the installation, also one that is turned off.

    The transaction commits when the block of the caller ends. When the block fails, no table
    changes, so the app server of before still fits them.

    The app server of before serves while core adds a table or a column that takes an empty value.
    For each other change, the requests to it wait until the caller resumes them."""
    core_revisions, listed = await _list_table_changes(client)
    tables_engine = create_async_engine(get_tables_login_url(get_settings()), poolclass=NullPool)
    try:
        plan = await _plan_table_changes(
            tables_engine,
            core_revisions,
            listed,
            checked_files,
            all_app_names,
            is_risk_confirmed=is_risk_confirmed,
        )
        if connected_app_server.client and plan.needs_hold:
            connected_app_server.client.hold_requests()
        async with _run_table_plan(tables_engine, plan, all_app_names) as backups:
            yield {"table_changes": plan.statements, "table_backups": backups}
    except TableChangeError as error:
        raise InstallError(str(error)) from error
    except OperationalError as error:
        raise InstallError(
            "Druks cannot open the apps database with the login of the tables: "
            f"{' '.join(str(error.orig).split())} Run the installer again. It makes the login, "
            "or its log gives the SQL that an administrator must run."
        ) from error
    finally:
        await tables_engine.dispose()
