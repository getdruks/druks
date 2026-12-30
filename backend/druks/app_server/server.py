"""The HTTP routes of the app server. Core sends each request."""

import asyncio
import hashlib
from base64 import b64encode
from typing import Annotated

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from druks.apps.exceptions import InvalidSettingsError
from druks.database import configure_session, create_async_engine_from_url
from druks.durable.engine import configure_engine, step_session
from druks.manifests.steps import list_held_timers, list_timer_starts, read_tick_rows
from druks.registry import get_app, get_workflow, workflow_registry
from druks.settings import get_settings
from druks.workflows import Workflow

from . import requests, schemas
from .copies import save_copies
from .exceptions import CallRefusedError, FilesRefusedError, InstallError
from .loader import load_files
from .packages import check_size, get_digest, get_release
from .polls import poll
from .runs import take_step
from .signature import HEALTH_PATH, PROTOCOL, SignatureMiddleware
from .tables import list_changes, list_migrations
from .wheels import install_wheels

# The app server writes each file in a folder, so a name holds no path.
FileName = Annotated[str, StringConstraints(pattern=r"^[^/\x00]+\.yaml$")]


class Release:
    """The release that an app server serves. An app server takes one set of files in its life."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.has_packages = False
        self.digest = ""
        self.manifest: dict = {}
        self.refusals: list[str] = []

    async def install(self, call: schemas.PackagesCall) -> dict:
        """Install the packages of ``call``, which name the release from then on."""
        if self.has_packages or self.digest:
            raise CallRefusedError(
                409,
                "has_packages",
                "The app server has its packages. Start a new app server for others.",
            )
        self.has_packages = True
        built, wheels = await install_wheels(call.source, call.wheels, is_resolved=call.is_resolved)
        try:
            check_size(wheels.values())
        except InstallError as error:
            raise CallRefusedError(422, "package_refused", str(error)) from error
        self.name = get_release(hashlib.sha256(wheel).hexdigest() for wheel in wheels.values())
        return {
            "built": built,
            "wheels": {name: b64encode(wheel).decode() for name, wheel in wheels.items()},
        }

    def load(self, files: dict[str, str], disabled_apps: list[str]) -> dict:
        """The manifest of ``files`` without ``disabled_apps``. The same call again gives the
        same answer."""
        digest = get_digest(files, disabled_apps)
        if self.digest and self.digest != digest:
            raise CallRefusedError(
                409,
                "other_files",
                "The app server has other files. Start a new app server for these.",
            )
        if not self.digest:
            self.digest = digest
            try:
                self.manifest = load_files(files, disabled_apps)
            except FilesRefusedError as error:
                self.refusals = error.refusals
        if self.refusals:
            raise CallRefusedError(422, "files_refused", self.refusals)
        return self.manifest

    def check_app(self, name: str | None, release_name: str) -> None:
        """Refuse a call for another release, and one for the app ``name`` when it did not
        load."""
        if release_name != self.name:
            raise CallRefusedError(
                409,
                "other_release",
                f"The call is for the release {release_name}, and the app server serves the "
                f"release {self.name}.",
            )
        self.check_loaded(name)

    def check_loaded(self, name: str | None) -> None:
        """Refuse a call for the app ``name`` when it did not load."""
        for app in self.get_manifest()["apps"]:
            if app["name"] == name and app["status"] == "failed":
                raise CallRefusedError(
                    503, "app_failed", f"The app {name} did not load: {app['error']}"
                )

    def get_workflow(self, kind: str) -> type[Workflow]:
        """The workflow ``kind``. A run goes on in an app server of each release, so its calls name
        none."""
        app_name, _, _ = kind.rpartition(".")
        self.check_loaded(app_name)
        manifest = self.get_manifest()
        for owner in [manifest, *manifest["apps"]]:
            if kind in [workflow["kind"] for workflow in owner["workflows"]]:
                return get_workflow(kind)
        raise CallRefusedError(404, "no_workflow", f"The app server has no workflow {kind}.")

    def get_manifest(self) -> dict:
        if self.manifest:
            return self.manifest
        raise CallRefusedError(409, "no_files", "The app server has no files yet. Send them first.")

    def get_health(self) -> dict:
        apps = [
            {key: app[key] for key in ("name", "status", "error") if key in app}
            for app in self.manifest.get("apps", [])
        ]
        return {
            "protocol": PROTOCOL,
            "release": self.name,
            "files": self.digest if self.manifest else None,
            "apps": apps,
        }


async def wait_for_hang_up(request: Request) -> None:
    """Return when the caller closes the connection. The body of ``request`` is read."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


def create_app(release_name: str) -> SignatureMiddleware:
    """The app server for one release. The secret of the settings signs each
    message."""
    release = Release(release_name)
    engine = create_async_engine_from_url(get_settings().database_url.get_secret_value())
    configure_engine(engine)
    configure_session(engine)
    app = FastAPI(openapi_url=None)
    # The step that runs for each run.
    steps: dict[str, asyncio.Task[dict]] = {}

    @app.exception_handler(CallRefusedError)
    async def refuse(request: Request, error: CallRefusedError) -> JSONResponse:
        return JSONResponse({"detail": error.detail, "code": error.code}, error.status)

    @app.get(HEALTH_PATH)
    async def get_health() -> dict:
        return release.get_health()

    @app.put("/_druks/packages")
    async def put_packages(call: schemas.PackagesCall) -> dict:
        return await release.install(call)

    # The load holds the event loop, so a second call waits for the first one.
    @app.put("/_druks/files")
    async def put_files(
        files: Annotated[dict[FileName, str], Body()], disabled_apps: Annotated[list[str], Body()]
    ) -> dict:
        return release.load(files, disabled_apps)

    @app.get("/_druks/manifest")
    async def get_manifest() -> dict:
        return release.get_manifest()

    @app.post("/_druks/tables")
    async def post_tables(
        core_revisions: Annotated[dict[str, str], Body(embed=True)],
    ) -> dict:
        """What the tables of the App files and of the Python apps need. Core runs the
        changes."""
        apps = [app["name"] for app in release.get_manifest()["apps"] if app["status"] == "loaded"]
        async with engine.connect() as connection:
            listed = await connection.run_sync(list_changes)
            written = await connection.run_sync(list_migrations, apps, core_revisions)
        refusals = listed["refusals"] + written["refusals"]
        return listed | written | {"refusals": refusals}

    @app.post("/_druks/requests")
    async def post_request(request: schemas.RouteRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return await requests.run_route(request)

    @app.post("/_druks/webhooks")
    async def post_webhook(request: schemas.WebhookRequest) -> dict:
        release.check_app(request.app, request.release)
        return await requests.run_webhook(request)

    @app.post("/_druks/events")
    async def post_event(request: schemas.EventRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return await requests.run_event(request)

    @app.post("/_druks/pages")
    async def post_page(request: schemas.RouteRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return await requests.run_route(request)

    @app.post("/_druks/summaries")
    async def post_summaries(request: schemas.SummariesRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return {"summaries": await requests.list_summaries(request)}

    @app.post("/_druks/counts")
    async def post_counts(request: schemas.CountsRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return {"counts": await requests.count_pages(request)}

    @app.post("/_druks/rows")
    async def post_rows(request: schemas.RowsRequest) -> dict:
        release.check_app(request.app, request.release)
        await save_copies(request.copies)
        return {"rows": await requests.read_rows(request)}

    @app.post("/_druks/timers")
    async def post_timers(owner: schemas.AppReference) -> dict:
        """The timers of the rows of an app that hold a time ahead."""
        release.check_app(owner.app, owner.release)
        return {"timers": await list_held_timers(get_app(owner.app))}

    @app.post("/_druks/starts")
    async def post_starts(request: schemas.StartsRequest) -> dict:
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

    @app.post("/_druks/approvals")
    async def post_approval(request: schemas.ApprovalRequest) -> dict:
        """The values of an approval that changed in the row while its question was open."""
        workflow = release.get_workflow(request.kind)
        async with step_session() as session:
            changed_fields = await workflow.list_changed_fields(
                session, row_id=request.row_id, approves=request.approves, shown=request.shown
            )
        return {"changed_fields": changed_fields}

    @app.post("/_druks/settings")
    async def post_settings(request: schemas.SettingsRequest) -> dict:
        """The answer to a question about settings, or why they do not take the value."""
        if request.app:
            release.check_app(request.app, request.release)
            return await requests.answer_settings(request)
        workflow = release.get_workflow(request.kind)
        try:
            value = workflow._check_setting(request.overrides, request.field, request.value)
        except InvalidSettingsError as error:
            return {"refused_fields": error.problems}
        except ValueError as error:
            return {"refusal": str(error)}
        return {"answer": value}

    @app.post("/_druks/watchers/{name}/poll")
    async def post_poll(name: str, request: schemas.PollRequest) -> dict:
        release.check_app(None, request.release)
        workflow = workflow_registry.get(name)
        if not workflow or not workflow.watcher:
            raise CallRefusedError(404, "no_watcher", f"The app server has no watcher {name}.")
        return await poll(workflow.watcher, request)

    @app.post("/_druks/runs/{run_id}/step")
    async def post_step(run_id: str, call: schemas.StepCall, request: Request) -> dict:
        workflow = release.get_workflow(call.run.kind)
        await save_copies(call.copies)
        # Core lost the connection of a call that still runs, and calls again. Two copies of
        # one step must not run together.
        while running := steps.get(run_id):
            # A second cancel would end the wait of the first one for the end of the step.
            if not running.cancelling():
                running.cancel()
            await asyncio.wait({running})
        step = steps[run_id] = asyncio.create_task(take_step(workflow, run_id, call))
        step.add_done_callback(lambda _: steps.pop(run_id))
        hang_up = asyncio.create_task(wait_for_hang_up(request))
        try:
            await asyncio.wait({step, hang_up}, return_when=asyncio.FIRST_COMPLETED)
            if step.done() and not step.cancelled():
                return step.result()
            raise CallRefusedError(499, "replaced", "Core closed the connection or called again.")
        finally:
            if not step.cancelling():
                step.cancel()
            hang_up.cancel()

    # Around the whole app, so that the answer to an error of the app server is signed too.
    return SignatureMiddleware(app, get_settings().app_server_secret.get_secret_value().encode())
