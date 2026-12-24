"""The apps of an apps box in web, where DBOS runs their workflows. The box runs the steps."""

import asyncio
import importlib.util
import sys
from importlib.machinery import ModuleSpec

from dbos import DBOS, StepOptions

from druks import registry
from druks.apps import App
from druks.durable.engine import step_session
from druks.durable.exceptions import FatalError
from druks.durable.models import Run
from druks.manifests.constants import MAX_HOPS
from druks.user_settings.models import SettingsOverride
from druks.workflows import _IO_RETRIES, Workflow

from .client import BoxClient
from .exceptions import RunFailedError
from .schemas import AnyInput


def declare_apps(box: BoxClient, manifest: dict) -> None:
    """Make the App class of each app of ``manifest`` that loaded in ``box``, and the
    Workflow class of each workflow. ``register_workflows()`` then gives them to DBOS."""
    for app in manifest["apps"]:
        if app["status"] != "loaded":
            continue
        # The code of the app is only in the box. Its package here is only in memory, so
        # Druks finds no module under it.
        package = f"druks_box_{app['name']}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
        registry.app_registry.register(
            type(app["name"], (App,), {"name": app["name"], "package": package})
        )
        for workflow in app["workflows"]:
            declare_workflow(box, workflow, {"__module__": f"{package}.workflows"})
    for workflow in manifest["workflows"]:
        declare_workflow(box, workflow, {"app": None})


def declare_workflow(box: BoxClient, workflow: dict, owner: dict) -> None:
    """Make the Workflow class of ``workflow``. ``owner`` holds the attribute that says
    which app has it."""
    name = workflow["kind"].rpartition(".")[2]
    type(
        name,
        (Workflow,),
        {
            **owner,
            "kind": name,
            "box": box,
            "run_multistep": run_in_box,
            # The class of the input is in the box, which checks the input at the first call.
            "_run_input_model": AnyInput if workflow["input_schema"] else None,
            "_runs_wait_in_line": workflow["runs_wait_in_line"],
            # Only a workflow of a file has a fingerprint. Its runs can go on in another
            # release, and those of Python code cannot.
            "_fingerprint": workflow["fingerprint"],
            "_release": "" if workflow["fingerprint"] else box.release,
            "_max_depth": MAX_HOPS if workflow["fingerprint"] else 0,
        },
    )


# An input can have any name, also ``self``.
async def run_in_box(self: Workflow, /, **_input) -> object:
    """The body of each workflow of a box: call the box for one operation after another,
    until the run ends."""

    async def read_context() -> dict:
        async with step_session() as session:
            run = await session.get_one(Run, self.workflow_id)
            since = await run.get_since()
            return {
                "release": await run.get_release(),
                "settings": await SettingsOverride.get_workflow_overrides(session, self.kind),
                "started_at": (await run.get_first_started_at()).isoformat(),
                "since": since.isoformat() if since else None,
                "timezone": self.account.local_timezone,
            }

    # One read for the whole run: a setting that changes later does not change the run.
    context = await DBOS.run_step_async(
        StepOptions(name="run.context", **_IO_RETRIES), read_context
    )
    release = context.pop("release") or self.box.release
    call = {
        "run": {"kind": self.kind, "release": release},
        "subject": self._subject,
        "account_id": self.account_id,
        "input": self.input.model_dump(mode="json") if self.input else {},
        **context,
    }
    history = []
    while True:
        answer = await DBOS.run_step_async(
            StepOptions(name=f"{self.kind}.{len(history)}", preemptible=True),
            take_step,
            self.box,
            self.workflow_id,
            call | {"history": history},
        )
        match answer["op"]:
            case "done":
                return answer["result"]
            case "failed":
                raise RunFailedError(
                    answer["error"],
                    code=answer["code"],
                    broadcast_topic=answer["broadcast_topic"],
                    broadcast_facts=answer["broadcast_facts"],
                )
            case "mismatch":
                raise FatalError(
                    f"The workflow took another way than before. Its operation "
                    f"{answer['position']} was '{answer['expected']}', and it is now "
                    f"'{answer['found']}'."
                )
            case "announce":
                await self._announce(
                    answer["topic"], answer["facts"], is_feed_only=answer["is_feed_only"]
                )
        history.append(answer)


async def take_step(box: BoxClient, run_id: str, call: dict) -> dict:
    """The next answer of the box, after the tries that its step has. The waits between
    them are those of a step in web."""
    tries = 0
    while True:
        answer = await box.take_step(run_id, call)
        if answer["op"] != "error" or not answer["retryable"] or tries == answer["retries"]:
            return answer
        await asyncio.sleep(2**tries)
        tries += 1
