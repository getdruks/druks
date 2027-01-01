"""The pages and the boards of an app of an app server in web. The app server reads the rows, and
core has the runs."""

import base64
import json
import logging
from collections.abc import Awaitable
from functools import partial
from typing import TypeVar

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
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


def declare_pages(app_manifest: dict) -> dict:
    """The attributes that give an ``AppServerApp`` its pages, as ``app_manifest`` lists them."""
    pages = {}
    # A parent comes before its children, and the order of the tabs is that of the app.
    for page in sorted(app_manifest["pages"], key=lambda page: page["order"]):
        pages[page["name"]] = _make_page_route(page, pages.get(page["parent"]))
    routes = [pages[page["name"]] for page in app_manifest["pages"]]
    operations = {entry["id"]: Operation(**entry) for entry in app_manifest["operations"]}
    return {
        "navigation": app_manifest["navigation"],
        "_pages": routes,
        "_operations": operations,
        "_subject_types": app_manifest["subject_types"],
    }


def _make_page_route(page: dict, parent: PageRoute | None) -> PageRoute:
    async def read_page() -> None:
        """The function of the page is only in the app server, which ``make_page_router`` asks."""

    read_page.__name__ = page["name"]
    subject = Follows(subject_type=page["subject_type"]) if page["subject_type"] else None
    return PageRoute(page["path"], read_page, label=page["label"], parent=parent, subject=subject)


async def has_subject(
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
        http_request: Request,
        session: SessionDep,
        account: Account = Depends(current_account),
        conversation: Conversation | None = Depends(current_conversation),
    ) -> Response:
        copies = await read_copies(session, account_ids=[account.id], app=app)
        copies["deleted_files"] = await FileRecord.get_deletion_times(session, app.name)
        request = app_server_routes.make_route_request(
            app,
            http_request,
            account,
            conversation,
            copies=copies,
            overrides=await SettingsOverride.get_app_overrides(session, app.name),
        )
        if app.has_app_file:
            needs = await _read_page_needs(session, app, account)
            request["needs"] = needs.model_dump(mode="json")
        # The app server can take long.
        await session.commit()
        answer = await read_or_refuse(app, app.app_server.read_page(request))
        await app_server_routes.ask_to_confirm_start(session, conversation, answer)
        values = {
            **await _read_marked_statuses(session, app, answer["marked_subjects"], account),
            **await _read_marked_activity(session, app, answer["marked_activity"], account),
        }
        if values:
            page = _fill_marks(json.loads(base64.b64decode(answer["body"])), values)
            answer["body"] = base64.b64encode(json.dumps(page).encode())
        return await app_server_routes.do_actions_and_respond(answer)

    for path in ("", "/{path:path}"):
        router.add_api_route(path, read_page, methods=["GET"], include_in_schema=False)
    return router


async def _read_page_needs(session: AsyncSession, app: type[App], account: Account) -> PageNeeds:
    """What a page of the App file of ``app`` reads in the tables of core."""
    form_types = app._form_types
    services = [
        service for service in registry.service_registry.all() if service.slug in form_types
    ]
    # The workflows that a person starts without a row, as Overview lists them.
    overview_kinds = [
        workflow.kind
        for workflow in app.workflows.all()
        if workflow._get_app_server_operation() and not workflow._has_rows_in_app_server()
    ]
    work = file_pages.get_runs_needing_attention(app, app.subject_types(), account)
    rows = await session.execute(select(*(work.c[name] for name in RowRun.model_fields)))
    return PageNeeds(
        row_runs=[RowRun.model_validate(dict(row)) for row in rows.mappings()],
        row_statuses=await _list_unfinished_row_statuses(session, app, account),
        # The app server knows which rows have a page, and leaves out the questions about them.
        questions=await file_pages.list_open_questions(app, [], account),
        recent_runs=await file_pages.list_recent_runs(overview_kinds, account),
        usernames=await file_pages.list_usernames(app) if "user" in form_types else [],
        logins={service.slug: await file_pages.list_logins(service) for service in services},
    )


async def _list_unfinished_row_statuses(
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


async def _read_marked_statuses(
    session: AsyncSession, app: type[App], marked_subjects: dict[str, list[str]], account: Account
) -> dict[str, dict]:
    """The status of each subject of ``marked_subjects``, by its mark."""
    statuses = {}
    if subjects := {mark: tuple(subject) for mark, subject in marked_subjects.items()}:
        found = await app.get_statuses_for_subjects(session, list(subjects.values()), account)
        for mark, subject in subjects.items():
            statuses[mark] = found[subject].model_dump(mode="json", by_alias=True)
    return statuses


async def _read_marked_activity(
    session: AsyncSession, app: type[App], marked_activity: dict[str, dict], account: Account
) -> dict[str, list[dict]]:
    """The lines of each ``SubjectActivity`` of ``marked_activity``, by its mark."""
    lines = {}
    for mark, shown in marked_activity.items():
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


def _fill_marks(page_part: object, values_by_mark: dict[str, object]) -> object:
    """``page_part``, a part of the JSON of a page, with each of ``values_by_mark`` in the place
    of its mark."""
    match page_part:
        case dict():
            return {name: _fill_marks(each, values_by_mark) for name, each in page_part.items()}
        case list():
            return [_fill_marks(each, values_by_mark) for each in page_part]
        case str():
            return values_by_mark.get(page_part, page_part)
    return page_part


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
    copies = await read_copies(session, account_ids=[account.id] if account else [])
    overrides = await SettingsOverride.get_app_overrides(session, app.name)
    # The app server can take long.
    await session.commit()
    request = {
        "id": str(uuid7()),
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
    summaries = await read_or_refuse(app, app.app_server.list_summaries(request))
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


async def read_or_refuse(app: type[App], reading: Awaitable[T]) -> T:
    """What the app server of ``app`` answers to a read, or the error of the route."""
    with app_server_routes.refuse_without_app_server(
        f"The app {app.name} does not answer now. Try again in a minute."
    ):
        try:
            return await reading
        except AppServerDownError as error:
            logger.warning(
                "The app server did not answer a read of the app %s. %s", app.name, error
            )
            raise
