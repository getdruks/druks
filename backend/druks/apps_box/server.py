"""The HTTP server of the apps box. Core sends each request."""

import asyncio
import hashlib
import json
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Request
from pydantic import StringConstraints

from druks.registry import get_workflow
from druks.settings import get_settings
from druks.workflows import Workflow

from .exceptions import FilesRefusedError
from .loader import load_files
from .runs import take_step
from .schemas import StepCall
from .signature import HEALTH_PATH, PROTOCOL, SignatureMiddleware

# The box writes each file in a folder, so a name holds no path.
FileName = Annotated[str, StringConstraints(pattern=r"^[^/\x00]+\.yaml$")]


class Release:
    """The release that a box serves. A box takes one set of files in its life."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.digest = ""
        self.manifest: dict = {}
        self.refusals: list[str] = []

    def load(self, files: dict[str, str]) -> dict:
        """The manifest of ``files``. The same files again give the same answer."""
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        if self.digest and self.digest != digest:
            raise HTTPException(409, "The box has other files. Start a new box for these.")
        if not self.digest:
            self.digest = digest
            try:
                self.manifest = load_files(files)
            except FilesRefusedError as error:
                self.refusals = error.refusals
        if self.refusals:
            raise HTTPException(422, self.refusals)
        return self.manifest

    def get_workflow(self, kind: str, release_name: str) -> type[Workflow]:
        """The workflow ``kind``, for a run of the release ``release_name``."""
        if release_name != self.name:
            raise HTTPException(409, f"The box serves the release {self.name}.")
        manifest = self.get_manifest()
        app_name, _, _ = kind.rpartition(".")
        for app in manifest["apps"]:
            if app["name"] == app_name and app["status"] == "failed":
                raise HTTPException(503, f"The app {app_name} did not load: {app['error']}")
        for owner in [manifest, *manifest["apps"]]:
            if kind in [workflow["kind"] for workflow in owner["workflows"]]:
                return get_workflow(kind)
        raise HTTPException(404, f"The box has no workflow {kind}.")

    def get_manifest(self) -> dict:
        if self.manifest:
            return self.manifest
        raise HTTPException(409, "The box has no files yet. Send them first.")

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
    """The server of the box for one release. The secret of the settings signs each
    message."""
    release = Release(release_name)
    app = FastAPI(openapi_url=None)

    @app.get(HEALTH_PATH)
    async def get_health() -> dict:
        return release.get_health()

    # The load holds the event loop, so a second call waits for the first one.
    @app.put("/_druks/files")
    async def put_files(files: Annotated[dict[FileName, str], Body(embed=True)]) -> dict:
        return release.load(files)

    @app.get("/_druks/manifest")
    async def get_manifest() -> dict:
        return release.get_manifest()

    @app.post("/_druks/runs/{run_id}/step")
    async def post_step(run_id: str, call: StepCall, request: Request) -> dict:
        workflow = release.get_workflow(call.run.kind, call.run.release)
        step = asyncio.create_task(take_step(workflow, run_id, call))
        hang_up = asyncio.create_task(wait_for_hang_up(request))
        try:
            await asyncio.wait({step, hang_up}, return_when=asyncio.FIRST_COMPLETED)
            if step.done():
                return step.result()
            raise HTTPException(499, "Core closed the connection.")
        finally:
            step.cancel()
            hang_up.cancel()

    # Around the whole app, so that the answer to an error of the box is signed too.
    return SignatureMiddleware(app, get_settings().apps_box_secret.get_secret_value().encode())
