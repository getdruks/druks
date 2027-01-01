"""The release that an app server serves: its packages, its files and its running steps."""

import asyncio
import hashlib
from base64 import b64encode

from druks.registry import get_workflow
from druks.workflows import Workflow

from .exceptions import CallRefusedError, FilesRefusedError, InstallError
from .install.packages import check_packages_size, get_files_digest, get_release_name
from .install.wheels import install_wheels
from .loader import load_files
from .runs.body import answer_step
from .schemas import PackagesRequest, StepRequest
from .signature import PROTOCOL


class Release:
    """The release that an app server serves. An app server takes one set of files in its life."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.has_packages = False
        self.files_digest = ""
        self.manifest: dict = {}
        self.refusals: list[str] = []
        # The step that runs for each run.
        self._running_steps: dict[str, asyncio.Task[dict]] = {}

    async def install_packages(self, request: PackagesRequest) -> dict:
        """Install the packages of ``request``, which name the release from then on."""
        if self.has_packages or self.files_digest:
            raise CallRefusedError(
                409,
                "has_packages",
                "The app server has its packages. Start a new app server for others.",
            )
        self.has_packages = True
        built, wheels = await install_wheels(
            request.source, request.wheels, is_resolved=request.is_resolved
        )
        try:
            check_packages_size(wheels.values())
        except InstallError as error:
            raise CallRefusedError(422, "package_refused", str(error)) from error
        self.name = get_release_name(hashlib.sha256(wheel).hexdigest() for wheel in wheels.values())
        return {
            "built": built,
            "wheels": {name: b64encode(wheel).decode() for name, wheel in wheels.items()},
        }

    def load_files(self, files: dict[str, str], disabled_apps: list[str]) -> dict:
        """The manifest of ``files`` without ``disabled_apps``. The same call again gives the
        same answer."""
        digest = get_files_digest(files, disabled_apps)
        if self.files_digest and self.files_digest != digest:
            raise CallRefusedError(
                409,
                "other_files",
                "The app server has other files. Start a new app server for these.",
            )
        if not self.files_digest:
            self.files_digest = digest
            try:
                self.manifest = load_files(files, disabled_apps)
            except FilesRefusedError as error:
                self.refusals = error.refusals
        if self.refusals:
            raise CallRefusedError(422, "files_refused", self.refusals)
        return self.manifest

    def check_request(self, app_name: str | None, release_name: str) -> None:
        """Refuse a call for another release, and one for the app ``app_name`` when it did
        not load."""
        if release_name != self.name:
            raise CallRefusedError(
                409,
                "other_release",
                f"The call is for the release {release_name}, and the app server serves the "
                f"release {self.name}.",
            )
        self.check_app_loaded(app_name)

    def check_app_loaded(self, app_name: str | None) -> None:
        """Refuse a call for the app ``app_name`` when it did not load."""
        for app in self.get_manifest()["apps"]:
            if app["name"] == app_name and app["status"] == "failed":
                raise CallRefusedError(
                    503, "app_failed", f"The app {app_name} did not load: {app['error']}"
                )

    def get_workflow(self, kind: str) -> type[Workflow]:
        """The workflow ``kind``. A run goes on in an app server of each release, so its calls name
        none."""
        app_name, _, _ = kind.rpartition(".")
        self.check_app_loaded(app_name)
        manifest = self.get_manifest()
        for owner in [manifest, *manifest["apps"]]:
            if kind in [workflow["kind"] for workflow in owner["workflows"]]:
                return get_workflow(kind)
        raise CallRefusedError(404, "no_workflow", f"The app server has no workflow {kind}.")

    async def start_step(
        self, workflow: type[Workflow], run_id: str, request: StepRequest
    ) -> asyncio.Task[dict]:
        """The task of the next step of the run, after the end of a step that still runs."""
        # Core lost the connection of a call that still runs, and calls again. Two copies of
        # one step must not run together.
        while running_step := self._running_steps.get(run_id):
            # A second cancel would end the wait of the first one for the end of the step.
            if not running_step.cancelling():
                running_step.cancel()
            await asyncio.wait({running_step})
        step = asyncio.create_task(answer_step(workflow, run_id, request))
        self._running_steps[run_id] = step
        step.add_done_callback(lambda _: self._running_steps.pop(run_id))
        return step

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
            "files": self.files_digest if self.manifest else None,
            "apps": apps,
        }
