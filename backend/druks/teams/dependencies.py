from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.app_server.constants import RETRY_SOON, STARTING
from druks.app_server.install.connection import is_waiting_for_app_server
from druks.browser.models import BrowserEntry, BrowserRecording
from druks.chat.bots.service import get_bot_connection
from druks.chat.models import Conversation
from druks.durable.models import AgentCall, Artifact, Run
from druks.exceptions import ObjectNotFound
from druks.files import File
from druks.files.models import FileRecord
from druks.notifications.models import Notification
from druks.registry import get_app, get_workflow
from druks.teams.exceptions import AppAccessDenied

if TYPE_CHECKING:
    from druks.apps import App


async def check_app(account: Account, name: str, not_found_error: ObjectNotFound) -> None:
    """Refuse an account that cannot use the app ``name``. Raise ``not_found_error`` when
    the app is not installed."""
    try:
        app = get_app(name)
    except KeyError as error:
        raise not_found_error from error
    if not await account.can_use_app(app):
        raise AppAccessDenied(account.username, name)


async def check_run(account: Account, run: Run, not_found_error: ObjectNotFound) -> None:
    """Refuse an account that cannot use the app of ``run``. Raise ``not_found_error`` when
    the account cannot see the run, as ``Run.is_visible_to`` says, and when no installed
    app and no Workflow file has the workflow."""
    workflow = run.workflow
    if await run.is_hidden_from(account):
        raise not_found_error
    if not workflow and is_waiting_for_app_server():
        # The app server declares the workflow of the run in a moment.
        raise HTTPException(status_code=503, detail=STARTING, headers=RETRY_SOON)
    if not workflow:
        raise not_found_error
    if workflow.app:
        await check_app(account, workflow.app, not_found_error)


def require_app_access(app: "type[App]") -> Callable[..., Awaitable[None]]:
    """The dependency that checks access to one app. The caller must be able to use the app."""

    async def require_access(account: Account = Depends(current_account)) -> None:
        if not await account.can_use_app(app):
            raise AppAccessDenied(account.username, app.name)

    return require_access


async def require_named_app_access(app: str, account: Account = Depends(current_account)) -> None:
    """The caller must be able to use the app that the ``app`` query parameter names. Druks
    answers 404 for an app that is not installed."""
    await check_app(account, app, ObjectNotFound("app", {"name": app}))


# Each dependency that follows finds the app in the request path. A path parameter in
# the signature of a dependency replaces the parameter of the route, and the description
# that a tool shows for it. Druks answers 404 for anything of an app that is not
# installed (removed, or `enabled = false`).


async def require_run_access(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to see the run and use its workflow. The route answers an
    unknown run."""
    run = await session.get(Run, request.path_params["run"])
    if run:
        await check_run(account, run, ObjectNotFound("run", {"id": run.id}))


async def require_call_access(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to see the call's run and use its workflow. The route
    answers an unknown call."""
    call = await session.get(AgentCall, request.path_params["call"])
    if call:
        await check_run(account, call.run, ObjectNotFound("agent call", {"id": call.id}))


async def require_artifact_access(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to see the run of the artifact's call and use its workflow.
    The route answers an unknown artifact."""
    artifact = await session.get(Artifact, request.path_params["artifact_id"])
    if artifact:
        call = await AgentCall.get(session, artifact.agent_call_id)
        await check_run(account, call.run, ObjectNotFound("artifact", {"id": artifact.id}))


async def require_file_access(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to use the file's app, and to see the chat that the file
    belongs to. For the file of a recording, the caller must be able to see the recording.
    The route answers an unknown file."""
    file_id = request.path_params["file_id"]
    not_found_error = ObjectNotFound("file", {"id": file_id})
    record = await session.get(FileRecord, file_id)
    recording_id = await session.scalar(
        select(BrowserEntry.recording_id).where(
            (BrowserEntry.screenshot == File(id=file_id))
            | (BrowserEntry.screen_recording == File(id=file_id))
        )
    )
    if recording_id:
        await BrowserRecording.get_for_account(session, recording_id, account)
    else:
        conversation = await Conversation.get_for_file(session, file_id)
        if conversation and not await Conversation.get_for_account(
            session, conversation.id, account
        ):
            raise not_found_error
        if record:
            await check_app(account, record.app, not_found_error)


async def require_notification_access(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to see the notification's run and use its workflow. The
    route answers an unknown notification. A notification with no run passes."""
    notification = await session.get(Notification, request.path_params["notification_id"])
    if notification and notification.run_id:
        run = await session.get(Run, notification.run_id)
        await check_run(account, run, ObjectNotFound("notification", {"id": notification.id}))


async def require_schedule_access(
    request: Request, account: Account = Depends(current_account)
) -> None:
    """The caller must be able to use the workflow of the schedule. The route answers an
    unknown kind."""
    kind = request.path_params["kind"]
    workflow = get_workflow(kind)
    if workflow and workflow.app:
        await check_app(account, workflow.app, ObjectNotFound("workflow", {"kind": kind}))


async def require_pairing_access(
    request: Request, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    """The caller must be able to use the app of the number. The route answers an unknown
    number."""
    connection = await get_bot_connection(session, request.path_params["connection_id"])
    if connection:
        not_found_error = ObjectNotFound("number", {"id": connection.id})
        await check_app(account, connection.identity["app"], not_found_error)
