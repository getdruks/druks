"""The pages, the boards and the page counts of an app of an app server in web. The app server reads
the rows, and core has the runs."""

import asyncio
import base64
import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Sequence
from functools import partial
from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks import registry
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.apps import App
from druks.apps.schemas import Operation
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.durable.enums import RunState
from druks.durable.exceptions import FatalError
from druks.durable.models import Run
from druks.durable.schemas import SubjectSummary
from druks.events.reads import get_activity_for_subjects, list_activity
from druks.files.models import FileRecord
from druks.manifests import pages as file_pages
from druks.services import Connection
from druks.ui.blocks import Follows, SubjectActivity
from druks.ui.page import PageRoute
from druks.user_settings.models import SettingsOverride

from . import routes as app_server_routes
from .copies import read_copies
from .exceptions import AppServerDownError
from .schemas import PageNeeds, RowRun, RowStatus

logger = logging.getLogger(__name__)

T = TypeVar("T")


class AppServerSummary(SubjectSummary, extra="allow"):
    """A summary of the app, whose own class is only in the app server."""


def declare_pages(app: dict) -> dict:
    """The attributes that give the class of an app its pages, as its manifest ``app`` lists
    them."""
    pages = {}
    # A parent comes before its children, and the order of the tabs is that of the app.
    for page in sorted(app["pages"], key=lambda page: page["order"]):
        pages[page["name"]] = _declare_page(page, pages.get(page["parent"]))
    routes = [pages[page["name"]] for page in app["pages"]]
    operations = {entry["id"]: Operation(**entry) for entry in app["operations"]}
    return {
        "navigation": app["navigation"],
        "pages": classmethod(lambda cls: routes),
        "operations": classmethod(lambda cls: operations),
        "subject_types": classmethod(lambda cls: app["subject_types"]),
        "has_subject": classmethod(_has_subject),
    }


def _declare_page(page: dict, parent: PageRoute | None) -> PageRoute:
    async def read_page() -> None:
        """The function of the page is only in the app server, which ``make_page_router`` asks."""

    read_page.__name__ = page["name"]
    subject = Follows(subject_type=page["subject_type"]) if page["subject_type"] else None
    return PageRoute(page["path"], read_page, label=page["label"], parent=parent, subject=subject)


async def _has_subject(
    app: type[App], session: AsyncSession, subject_type: str, subject_id: str
) -> bool:
    if subject_type not in app.subject_types():
        return False
    account = await Account.get_current(session)
    return bool(await _get_summary(app, subject_type, session, subject_id, account))


def make_page_router(app: type[App]) -> APIRouter:
    """One route for all pages of ``app``. The app server finds the page and checks its
    arguments."""
    router = APIRouter(prefix="/pages", tags=[f"{app.name}:pages"])

    async def read_page(
        request: Request,
        session: SessionDep,
        account: Account = Depends(current_account),
        conversation: Conversation | None = Depends(current_conversation),
    ) -> Response:
        copies = await read_copies(session, accounts=[account.id], app=app)
        copies["deleted_files"] = await FileRecord.get_deletion_times(session, app.name)
        call = app_server_routes.describe_request(
            app.app_server,
            app,
            request,
            account,
            conversation,
            copies=copies,
            overrides=await SettingsOverride.get_app_overrides(session, app.name),
        )
        if app.has_app_file:
            needs = await _read_needs(session, app, account)
            call["needs"] = needs.model_dump(mode="json")
        # The app server can take long.
        await session.commit()
        answer = await read_app_server(app, app.app_server.read_page(call))
        await app_server_routes.check_confirmation(session, conversation, answer)
        values = {
            **await _read_statuses(session, app, answer["marked_subjects"], account),
            **await _read_activity(session, app, answer["marked_activity"], account),
        }
        if values:
            page = _fill_marks(json.loads(base64.b64decode(answer["body"])), values)
            answer["body"] = base64.b64encode(json.dumps(page).encode())
        return await app_server_routes.finish(answer)

    for path in ("", "/{path:path}"):
        router.add_api_route(path, read_page, methods=["GET"], include_in_schema=False)
    return router


async def _read_needs(session: AsyncSession, app: type[App], account: Account) -> PageNeeds:
    """What a page of the App file of ``app`` reads in the tables of core."""
    form_types = app._app_server_form_types
    services = [
        service for service in registry.service_registry.all() if service.slug in form_types
    ]
    # The workflows that a person starts without a row, as Overview lists them.
    overview_kinds = [
        workflow.kind
        for workflow in app.workflows.all()
        if workflow._app_server_file
        and workflow._app_server_file["start_operation"]
        and not workflow._app_server_row
    ]
    return PageNeeds(
        row_runs=await _list_row_runs(session, app, account),
        row_statuses=await _list_row_statuses(session, app, account),
        # The app server knows which rows have a page, and leaves out the questions about them.
        questions=await file_pages.list_open_questions(app, [], account),
        recent_runs=await file_pages.list_recent_runs(overview_kinds, account),
        usernames=await file_pages.list_usernames(app) if "user" in form_types else [],
        logins={service.slug: await file_pages.list_logins(service) for service in services},
    )


async def _list_row_runs(session: AsyncSession, app: type[App], account: Account) -> list[RowRun]:
    work = file_pages.get_runs_needing_attention(app, app.subject_types(), account)
    columns = [work.c[name] for name in RowRun.model_fields]
    rows = await session.execute(select(*columns))
    return [RowRun.model_validate(dict(row)) for row in rows.mappings()]


async def _list_row_statuses(
    session: AsyncSession, app: type[App], account: Account
) -> list[RowStatus]:
    """The status of each row of ``app`` whose work did not finish. The page shows a row whose
    work finished as a row with no work."""
    runs = Run.get_status_runs([workflow.kind for workflow in app.workflows.all()], account)
    statement = select(runs.c.subject_type, runs.c.subject_id).where(
        runs.c.subject_type.in_(app.subject_types()), runs.c.state != RunState.FINISHED
    )
    identities = [tuple(row) for row in await session.execute(statement)]
    statuses = await app.get_statuses_for_subjects(session, identities, account)
    return [
        RowStatus(subject_type=subject_type, subject_id=subject_id, status=status)
        for (subject_type, subject_id), status in statuses.items()
    ]


async def _read_statuses(
    session: AsyncSession, app: type[App], marked: dict[str, list[str]], account: Account
) -> dict[str, dict]:
    """The status of each subject of ``marked``, by its mark."""
    statuses = {}
    if subjects := {mark: tuple(subject) for mark, subject in marked.items()}:
        found = await app.get_statuses_for_subjects(session, list(subjects.values()), account)
        for mark, subject in subjects.items():
            statuses[mark] = found[subject].model_dump(mode="json", by_alias=True)
    return statuses


async def _read_activity(
    session: AsyncSession, app: type[App], marked: dict[str, dict], account: Account
) -> dict[str, list[dict]]:
    """The lines of each ``SubjectActivity`` of ``marked``, by its mark."""
    lines = {}
    for mark, shown in marked.items():
        identity = subject_type, subject_id = tuple(shown["subject"])
        limits = {identity: shown["limit"]}
        if subject_type == Connection.subject_type:
            activity = await get_activity_for_subjects(session, app, limits, account)
        else:
            related_keys = {(type_, id): key for type_, id, key in shown["related"]}
            entries = await list_activity(session, app, identity, related_keys, shown["limit"])
            activity = {identity: entries}
        block = SubjectActivity(
            {"subject_type": subject_type, "subject_id": subject_id}, limit=shown["limit"]
        )
        lines[mark] = block.model_dump(mode="json", context={"activity": activity})["lines"]
    return lines


def _fill_marks(value: object, values: dict[str, object]) -> object:
    """``value``, a part of the JSON of a page, with each of ``values`` in the place of its
    mark."""
    match value:
        case dict():
            return {name: _fill_marks(each, values) for name, each in value.items()}
        case list():
            return [_fill_marks(each, values) for each in value]
        case str():
            return values.get(value, value)
    return value


def make_board_routers(app: type[App]) -> list[APIRouter]:
    """The board and the detail of each subject of ``app``."""
    return [
        app._make_subject_routes(
            subject_type,
            list_summaries=partial(_list_summaries, app, subject_type),
            get_summary=partial(_get_summary, app, subject_type),
        )
        for subject_type in app.subject_types()
    ]


async def _list_summaries(
    app: type[App],
    subject_type: str,
    session: AsyncSession,
    account: Account | None,
    *,
    subject_id: str | None = None,
) -> list[AppServerSummary]:
    copies = await read_copies(session, accounts=[account.id] if account else [])
    overrides = await SettingsOverride.get_app_overrides(session, app.name)
    # The app server can take long.
    await session.commit()
    request = {
        "id": str(uuid7()),
        "release": app.app_server.release,
        "app": app.name,
        "method": "GET",
        "path": f"/api/{app.name}/{subject_type}",
        "query": "",
        "headers": [],
        "body": "",
        "account_id": account and account.id,
        "copies": copies,
        "overrides": overrides,
        # A read starts nothing.
        "refuses_starts": True,
        "caller": {},
        "subject_type": subject_type,
        "subject_id": subject_id,
    }
    summaries = await read_app_server(app, app.app_server.list_summaries(request))
    return [AppServerSummary.model_validate(summary) for summary in summaries]


async def _get_summary(
    app: type[App],
    subject_type: str,
    session: AsyncSession,
    subject_id: str,
    account: Account | None,
) -> AppServerSummary | None:
    summaries = await _list_summaries(app, subject_type, session, account, subject_id=subject_id)
    return summaries[0] if summaries else None


async def read_app_server(app: type[App], reading: Awaitable[T]) -> T:
    """What the app server of ``app`` answers to a read, or the error of the route."""
    try:
        return await reading
    except AppServerDownError as error:
        logger.warning("The app server did not answer a read of the app %s. %s", app.name, error)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"The app {app.name} does not answer now. Try again in a minute.",
        ) from error
    except FatalError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


async def count_pages(
    session: AsyncSession,
    apps: Sequence[type[App]],
    waiting: dict[str, list[dict]],
    account: Account,
) -> dict[str, dict[str, int]]:
    """The number beside each page of ``apps``, by the name of the app and the address of the
    page. ``waiting`` holds the subject of each question for the account, by app. An app whose
    app server does not answer has no numbers."""

    async def count(app: type[App]) -> dict[str, int]:
        request = {
            "app": app.name,
            "release": app.app_server.release,
            "account_id": account.id,
            "copies": copies,
            "waiting": waiting[app.name],
        }
        try:
            return await app.app_server.count_pages(request)
        except (AppServerDownError, FatalError) as error:
            logger.warning("The app %s shows no page counts. %s", app.name, error)
            return {}

    copies = await read_copies(session, accounts=[account.id])
    # An app server can take seconds to answer.
    await session.commit()
    asked = [app for app in apps if waiting.get(app.name)]
    counts = await asyncio.gather(*(count(app) for app in asked))
    return {app.name: pages for app, pages in zip(asked, counts, strict=True)}


async def read_rows(
    session: AsyncSession, runs: Sequence[Row], account: Account
) -> dict[str, dict[tuple[str, str], dict]]:
    """What the app servers say about the row of each of ``runs``, by the name of the app and the
    type and the id of the row: whether it ``is_deleted``, whether ``account`` sees it, and
    then its ``title`` and its ``parents``. An app whose app server does not answer has no rows."""

    async def read(app: type[App]) -> dict[tuple[str, str], dict]:
        request = {
            "app": app.name,
            "release": app.app_server.release,
            "account_id": account.id,
            "copies": copies,
            "rows": asked[app],
        }
        try:
            return dict(zip(asked[app], await app.app_server.read_rows(request), strict=True))
        except (AppServerDownError, FatalError) as error:
            logger.warning("The Inbox shows less of the rows of the app %s. %s", app.name, error)
            return {}

    asked = defaultdict(list)
    for run in runs:
        workflow = registry.get_workflow(run.kind)
        app = registry.get_app(workflow.app) if workflow.app else None
        if run.subject_id and app and app.app_server:
            identity = (run.subject_type, run.subject_id)
            # The run holds what the Inbox shows of a row of a Python app that everyone sees.
            is_unknown = app.has_app_file or (
                workflow._app_server_row and workflow._has_owned_rows()
            )
            if is_unknown and identity not in asked[app]:
                asked[app].append(identity)
    answers = []
    if asked:
        copies = await read_copies(session, accounts=[account.id])
        # An app server can take seconds to answer.
        await session.commit()
        answers = await asyncio.gather(*(read(app) for app in asked))
    return {app.name: rows for app, rows in zip(asked, answers, strict=True)}
