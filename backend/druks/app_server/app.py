"""The HTTP routes of the app server. Core sends each request."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from druks.api.dependencies import EngineDep
from druks.database import configure_session, create_async_engine_from_url
from druks.durable.engine import configure_engine, step_session
from druks.manifests.steps import list_held_timers, list_timer_starts, read_tick_rows
from druks.registry import get_app, workflow_registry
from druks.settings import get_settings

from . import schemas
from .api import answer_route
from .calls import current_route_call
from .copies import save_copies
from .deliveries import answer_webhook
from .exceptions import CallRefusedError
from .install.table_sql import list_app_file_changes, list_python_app_migrations
from .polls import answer_poll
from .reads import answer_counts, answer_rows, answer_summaries
from .release import Release
from .runs.replay import current_replay
from .settings import answer_app_settings, answer_workflow_setting
from .signature import HEALTH_PATH, SignatureMiddleware
from .subscribers import answer_event

# The app server writes each file in a folder, so a name holds no path.
FileName = Annotated[str, StringConstraints(pattern=r"^[^/\x00]+\.yaml$")]

router = APIRouter()


def create_server(release_name: str) -> SignatureMiddleware:
    """The app server for one release. The secret of the settings signs each
    message."""
    settings = get_settings()
    engine = create_async_engine_from_url(settings.database_url.get_secret_value())
    configure_engine(engine)
    configure_session(engine)
    server = FastAPI(openapi_url=None)
    server.state.engine = engine
    server.state.release = Release(release_name)
    server.add_exception_handler(CallRefusedError, answer_refusal)
    server.include_router(router)
    # Around the whole server, so that the answer to an error of the app server is signed too.
    return SignatureMiddleware(server, settings.app_server_secret.get_secret_value().encode())


def add_call_to_log_line(record: logging.LogRecord) -> bool:
    """A log filter that drops nothing: a line that the app server writes during a call starts with
    the run and the position that core asked for, or with the route or the event."""
    call = ""
    if replay := current_replay.get():
        call = f"run {replay.id}, position {len(replay.history)}"
    elif route_call := current_route_call.get():
        call = route_call.label
    if call:
        record.msg = f"[{call}] {record.getMessage()}"
        record.args = ()
    return True


async def answer_refusal(http_request: Request, error: CallRefusedError) -> JSONResponse:
    return JSONResponse({"detail": error.detail, "code": error.code}, error.status)


async def get_served_release(http_request: Request) -> Release:
    return http_request.app.state.release


ReleaseDep = Annotated[Release, Depends(get_served_release)]


@router.get(HEALTH_PATH)
async def get_health(release: ReleaseDep) -> dict:
    return release.get_health()


@router.put("/_druks/packages")
async def put_packages(request: schemas.PackagesRequest, release: ReleaseDep) -> dict:
    return await release.install_packages(request)


# The load holds the event loop, so a second call waits for the first one.
@router.put("/_druks/files")
async def put_files(
    files: Annotated[dict[FileName, str], Body()],
    disabled_apps: Annotated[list[str], Body()],
    release: ReleaseDep,
) -> dict:
    return release.load_files(files, disabled_apps)


@router.get("/_druks/manifest")
async def get_manifest(release: ReleaseDep) -> dict:
    return release.get_manifest()


@router.post("/_druks/tables")
async def post_tables(
    core_revisions: Annotated[dict[str, str], Body(embed=True)],
    release: ReleaseDep,
    engine: EngineDep,
) -> dict:
    """What the tables of the App files and of the Python apps need. Core runs the
    changes."""
    apps = [app["name"] for app in release.get_manifest()["apps"] if app["status"] == "loaded"]
    async with engine.connect() as connection:
        file_changes = await connection.run_sync(list_app_file_changes)
        migrations = await connection.run_sync(list_python_app_migrations, apps, core_revisions)
    refusals = file_changes["refusals"] + migrations["refusals"]
    return file_changes | migrations | {"refusals": refusals}


@router.post("/_druks/requests")
@router.post("/_druks/pages")
async def post_route(request: schemas.RouteRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    await save_copies(request.copies)
    return await answer_route(request)


@router.post("/_druks/webhooks")
async def post_webhook(request: schemas.WebhookRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    return await answer_webhook(request)


@router.post("/_druks/events")
async def post_event(request: schemas.EventRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    await save_copies(request.copies)
    return await answer_event(request)


@router.post("/_druks/summaries")
async def post_summaries(request: schemas.SummariesRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    await save_copies(request.copies)
    return await answer_summaries(request)


@router.post("/_druks/counts")
async def post_counts(request: schemas.CountsRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    await save_copies(request.copies)
    return await answer_counts(request)


@router.post("/_druks/rows")
async def post_rows(request: schemas.RowsRequest, release: ReleaseDep) -> dict:
    release.check_request(request.app, request.release)
    await save_copies(request.copies)
    return await answer_rows(request)


@router.post("/_druks/timers")
async def post_timers(request: schemas.AppRequest, release: ReleaseDep) -> dict:
    """The timers of the rows of an app that hold a time ahead."""
    release.check_request(request.app, request.release)
    return {"timers": await list_held_timers(get_app(request.app))}


@router.post("/_druks/starts")
async def post_starts(request: schemas.StartsRequest, release: ReleaseDep) -> dict:
    """What a timer that goes off starts, or what a tick of the cron of a workflow with
    a record finds in the rows."""
    workflow = release.get_workflow(request.kind)
    if timer := request.timer:
        starts = await list_timer_starts(
            workflow(),
            workflow.manifest,
            row_id=timer.row_id,
            time=timer.time,
            account_id=timer.account_id,
        )
        return {"starts": starts}
    return await read_tick_rows(workflow(), workflow.manifest, workflow.records)


@router.post("/_druks/approvals")
async def post_approval(request: schemas.ApprovalRequest, release: ReleaseDep) -> dict:
    """The values of an approval that changed in the row while its question was open."""
    workflow = release.get_workflow(request.kind)
    async with step_session() as session:
        changed_fields = await workflow.list_changed_fields(
            session, row_id=request.row_id, approves=request.approves, shown=request.shown
        )
    return {"changed_fields": changed_fields}


@router.post("/_druks/settings")
async def post_settings(request: schemas.SettingsRequest, release: ReleaseDep) -> dict:
    """The answer to a question about settings, or why they do not take the value."""
    if request.app:
        release.check_request(request.app, request.release)
        return await answer_app_settings(request)
    return await answer_workflow_setting(release.get_workflow(request.kind), request)


@router.post("/_druks/watchers/{name}/poll")
async def post_poll(name: str, request: schemas.PollRequest, release: ReleaseDep) -> dict:
    release.check_request(None, request.release)
    workflow = workflow_registry.get(name)
    if not workflow or not workflow.watcher:
        raise CallRefusedError(404, "no_watcher", f"The app server has no watcher {name}.")
    return await answer_poll(workflow.watcher, request)


@router.post("/_druks/runs/{run_id}/step")
async def post_step(
    run_id: str, request: schemas.StepRequest, http_request: Request, release: ReleaseDep
) -> dict:
    workflow = release.get_workflow(request.run.kind)
    await save_copies(request.copies)
    step = await release.start_step(workflow, run_id, request)
    disconnect = asyncio.create_task(wait_for_disconnect(http_request))
    try:
        await asyncio.wait({step, disconnect}, return_when=asyncio.FIRST_COMPLETED)
        if step.done() and not step.cancelled():
            return step.result()
        raise CallRefusedError(499, "replaced", "Core closed the connection or called again.")
    finally:
        if not step.cancelling():
            step.cancel()
        disconnect.cancel()


async def wait_for_disconnect(http_request: Request) -> None:
    """Return when core closes the connection. The body of ``http_request`` is read."""
    while (await http_request.receive())["type"] != "http.disconnect":
        pass
