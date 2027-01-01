"""What the app server reads for the pages, the boards, the page counts and the Inbox of core."""

import logging

from druks import registry
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps import App
from druks.durable.engine import step_session
from druks.events.reads import list_related_keys
from druks.manifests import pages
from druks.services import Connection
from druks.ui import Page, SubjectActivity

from . import calls, schemas
from .errors import get_failure_reason
from .exceptions import CallRefusedError

logger = logging.getLogger(__name__)


async def get_page_context(app: type[App], page: Page, account: Account | None) -> dict:
    """The serialization context of ``page`` in the app server: the marks for what only core has. An
    activity of a subject that ``account`` cannot see has no mark. Core decides that for a
    sign-in, because it has the sign-ins."""
    route_call = calls.current_route_call.get()
    activities = {
        ((block.subject.subject_type, block.subject.subject_id), block.limit)
        for block in page.iter_parts(SubjectActivity)
    }
    related_keys = await list_related_keys(
        app,
        [subject for subject, _ in activities if subject[0] != Connection.subject_type],
        account,
    )
    return {
        "statuses": route_call.mark_statuses(page.subjects()),
        "activity_marks": {
            (subject, limit): route_call.mark_activity(
                subject, limit, related_keys.get(subject, {})
            )
            for subject, limit in activities
            if subject in related_keys or subject[0] == Connection.subject_type
        },
    }


async def answer_summaries(request: schemas.SummariesRequest) -> dict:
    """The board that the caller sees, or its one subject that ``request`` names."""
    calls.current_route_call.set(calls.RouteCall.from_request(request))
    current_account_id.set(request.account_id)
    app = registry.get_app(request.app)
    [subject_class] = [
        subject for subject in app.subjects() if subject.subject_type == request.subject_type
    ]
    try:
        async with step_session() as session:
            account = await Account.get_current(session)
            if request.subject_id:
                summary = await app._get_summary(subject_class, request.subject_id, account)
                summaries = [summary] if summary else []
            else:
                summaries = await app._list_summaries(subject_class, account)
            return {
                "summaries": [
                    summary.model_dump(mode="json", by_alias=True) for summary in summaries
                ]
            }
    except Exception as error:
        logger.exception("The board %s of the app %s failed.", request.subject_type, app.name)
        raise CallRefusedError(
            422,
            "board_failed",
            f"The board {request.subject_type} of the app failed: {get_failure_reason(error)}",
        ) from error


async def answer_counts(request: schemas.CountsRequest) -> dict:
    """The number beside each page of an App file, by the address of the page."""
    async with step_session() as session:
        account = await session.get_one(Account, request.account_id)
        counts = await pages.count_waiting_rows(
            registry.get_app(request.app), request.waiting, account
        )
        return {"counts": counts}


async def answer_rows(request: schemas.RowsRequest) -> dict:
    """What an item of the Inbox shows of each row of ``request``, in the same order: its
    title and the links to its parents when the account sees it. A row of a Python app has the
    title that its run holds, no parents, and does not read as deleted, as in web."""
    current_account_id.set(request.account_id)
    app = registry.get_app(request.app)
    async with step_session() as session:
        account = await session.get_one(Account, request.account_id)
        deleted_rows = set()
        visible_rows = {}
        if app.has_app_file:
            deleted_rows = await pages.list_deleted_identities(app, request.rows)
            rows = await pages.get_rows_by_identity(app, request.rows, account)
            for identity, row in rows.items():
                parents = await pages.list_parent_links(app, row)
                visible_rows[identity] = {
                    "title": row.key,
                    "parents": [link.model_dump(mode="json", by_alias=True) for link in parents],
                }
        else:
            for identity in await list_related_keys(app, request.rows, account):
                visible_rows[identity] = {"title": None, "parents": []}
        return {
            "rows": [
                {
                    "is_deleted": identity in deleted_rows,
                    "is_visible": identity in visible_rows,
                    **visible_rows.get(identity, {}),
                }
                for identity in request.rows
            ]
        }
