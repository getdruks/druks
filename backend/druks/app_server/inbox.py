"""What the Inbox and the page counts need from the app servers, in web. The app server reads the
rows, and core has the runs."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.accounts.models import Account
from druks.apps import App
from druks.durable.exceptions import FatalError

from .copies import read_copies
from .exceptions import AppServerDownError

logger = logging.getLogger(__name__)


async def read_page_counts(
    session: AsyncSession,
    apps: Sequence[type[App]],
    waiting_subjects: dict[str, list[dict]],
    account: Account,
) -> dict[str, dict[str, int]]:
    """The number beside each page of ``apps``, by the name of the app and the address of the
    page. ``waiting_subjects`` holds the subject of each question for the account, by app. An app
    whose app server does not answer has no numbers."""

    async def read_app_counts(app: type[App]) -> dict[str, int]:
        request = {
            "app": app.name,
            "account_id": account.id,
            "copies": copies,
            "waiting": waiting_subjects[app.name],
        }
        try:
            return await app.app_server.read_page_counts(request)
        except (AppServerDownError, FatalError) as error:
            logger.warning("The app %s shows no page counts. %s", app.name, error)
            return {}

    copies = await read_copies(session, account_ids=[account.id])
    # An app server can take seconds to answer.
    await session.commit()
    waiting_apps = [app for app in apps if waiting_subjects.get(app.name)]
    counts = await asyncio.gather(*(read_app_counts(app) for app in waiting_apps))
    return {app.name: pages for app, pages in zip(waiting_apps, counts, strict=True)}


async def read_run_rows(
    session: AsyncSession, runs: Sequence[Row], account: Account
) -> dict[str, dict[tuple[str, str], dict]]:
    """What the app servers say about the row of each of ``runs``, by the name of the app and the
    type and the id of the row: whether it ``is_deleted``, whether ``account`` sees it, and
    then its ``title`` and its ``parents``. An app whose app server does not answer has no rows."""

    async def read_app_rows(app: type[App]) -> dict[tuple[str, str], dict]:
        request = {
            "app": app.name,
            "account_id": account.id,
            "copies": copies,
            "rows": identities_by_app[app],
        }
        try:
            return dict(
                zip(
                    identities_by_app[app], await app.app_server.read_run_rows(request), strict=True
                )
            )
        except (AppServerDownError, FatalError) as error:
            logger.warning("The Inbox shows less of the rows of the app %s. %s", app.name, error)
            return {}

    identities_by_app = defaultdict(list)
    for run in runs:
        workflow = registry.get_workflow(run.kind)
        app = registry.get_app(workflow.app) if workflow.app else None
        if run.subject_id and app and app.app_server:
            identity = (run.subject_type, run.subject_id)
            # The run holds what the Inbox shows of a row of a Python app that everyone sees.
            is_unknown = app.has_app_file or (
                workflow._has_rows_in_app_server() and workflow._has_owned_rows()
            )
            if is_unknown and identity not in identities_by_app[app]:
                identities_by_app[app].append(identity)
    answers = []
    if identities_by_app:
        copies = await read_copies(session, account_ids=[account.id])
        # An app server can take seconds to answer.
        await session.commit()
        answers = await asyncio.gather(*(read_app_rows(app) for app in identities_by_app))
    return {app.name: rows for app, rows in zip(identities_by_app, answers, strict=True)}
