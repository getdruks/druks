"""The apps of an apps box in web, where DBOS runs their workflows. The box runs the steps."""

import asyncio
import importlib.util
import sys
from functools import partial
from importlib.machinery import ModuleSpec

from blinker import signal
from dbos import DBOS, StepOptions
from dbos import error as dbos_error

from druks import registry
from druks.apps import App
from druks.durable import exceptions as durable_exceptions
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.manifests.constants import MAX_HOPS
from druks.manifests.steps import (
    continue_waiting_runs,
    find_agent,
    record_agent,
    run_workflow_file,
)
from druks.sandbox.datastructures import Sandbox
from druks.user_settings.models import SettingsOverride
from druks.workflows import _IO_RETRIES, Workflow, _park

from . import instructions, steps
from .client import BoxClient
from .errors import dump_error
from .replay import to_json_value
from .schemas import AnyInput

# A read that can refuse. Another try of a refusal gives the same one.
_CHECK_RETRIES: StepOptions = {
    **_IO_RETRIES,
    # ast-grep-ignore: rule-3 -- DBOS gives each error of the step.
    "should_retry": lambda error: not isinstance(error, durable_exceptions.FatalError),
}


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
        app_class = type(
            app["name"],
            (App,),
            {
                "name": app["name"],
                "package": package,
                **instructions.declare_services(app["services"]),
            },
        )
        registry.app_registry.register(app_class)
        instructions.declare_instructions(
            app["instructions"],
            app_class.instructions,
            app=app["name"],
        )
        for workflow in app["workflows"]:
            declare_workflow(box, workflow, {"__module__": f"{package}.workflows"})
    instructions.declare_instructions(
        manifest["instructions"],
        registry.instruction_registry,
        app=None,
    )
    for workflow in manifest["workflows"]:
        # A declared service reads the ``name`` of the class that declares it.
        owner = {
            "app": None,
            "name": workflow["kind"],
            **instructions.declare_services(workflow["services"]),
        }
        declare_workflow(box, workflow, owner)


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
            "steps_reuse_sandbox": workflow["steps_reuse_sandbox"],
            "sandbox": get_sandbox(workflow),
            # Only a workflow of a file has a fingerprint. Its runs can go on in another
            # release, and those of Python code cannot.
            "_fingerprint": workflow["fingerprint"],
            "_release": "" if workflow["fingerprint"] else box.release,
            "_max_depth": MAX_HOPS if workflow["fingerprint"] else 0,
            "_checked_inputs": workflow["checked_inputs"],
            "_box_row": workflow["row"],
        },
    )
    if workflow["acts_as_user"]:
        signal("oauth.apps_changed").connect(continue_waiting_runs)


def get_sandbox(workflow: dict) -> Sandbox:
    if declared := workflow["sandbox"]:
        # A sandbox with no script text reads a file, and the file is only in the box.
        return Sandbox(**declared | {"script": declared["script"] or "\n"})
    return Workflow.sandbox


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
    self.pin = None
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
            case "failed" | "mismatch":
                raise instructions.get_end_error(answer)
            case "announce":
                await self._announce(
                    answer["topic"], answer["facts"], is_feed_only=answer["is_feed_only"]
                )
            case "step" | "error":
                pass
            case _:
                answer = await answer_operation(self, answer, call | {"history": history})
        history.append(answer)


async def answer_operation(run: Workflow, operation: dict, call: dict) -> dict:
    """Do ``operation`` and return its entry in the history, with its ``result`` or its
    ``error``. ``call`` is the call that the box answered with it. The error is a
    checkpoint, which a retry of the run reads."""
    entry = {key: operation[key] for key in ("op", "position", "name")}
    try:
        return entry | {"result": to_json_value(await do_operation(run, operation, call))}
    except dbos_error.DBOSUnexpectedStepError:
        # The replay of the run itself does not fit. The body cannot repair that.
        raise
    except dbos_error.DBOSMaxStepRetriesExceeded as error:
        # The last failure says why the operation stops.
        saved = dump_error(error.errors[-1])
    except Exception as error:  # noqa: BLE001 — the body gets each error, as in web
        saved = dump_error(error)

    async def save() -> dict:
        return saved

    error_name = f"{run.kind}.{operation['position']}.error"
    return entry | {"error": await DBOS.run_step_async(StepOptions(name=error_name), save)}


async def do_operation(run: Workflow, operation: dict, call: dict) -> object:
    """Do what the body of ``run`` asked for, as a workflow of web does it."""
    name = operation["name"]
    match operation["op"]:
        case "gate":
            return await _park(
                run,
                name,
                input_request=operation["input_request"],
                ttl_seconds=operation["ttl_seconds"],
                tells_on_wait=operation["tells_on_wait"],
                # The box has the class of the reply, and checks it.
                read_reply=lambda payload: {"answered_by": "", **payload},
            )
        case "instruction":
            return await instructions.run_instruction(run, operation, call)
        case "wait":
            return await run.wait(
                name, label=operation["label"], ttl_seconds=operation["ttl_seconds"]
            )
        case "sleep":
            return await run.sleep(
                operation["seconds"], label=operation["label"], until=operation["until"]
            )
        case "report":
            return await run.report(operation["blocks"])
        case "cost":
            return await run.get_cost()
        case "duration":
            return (await run.get_duration()).total_seconds()
        case "run":
            return await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{name}", preemptible=True),
                steps.run_script,
                run,
                operation,
                call,
            )
        case "call":
            return await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{name}", preemptible=True),
                steps.call_service,
                run,
                operation,
            )
        case "sign_ins":
            return await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{name}.actor"), steps.find_sign_ins, run, operation
            )
        case "agent":
            run.agent_id = await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.run.agent"), find_agent, run.kind, name
            )
            await record_agent(run, tells_outputs=operation["tells_outputs"])
            return run.agent_id
        case "pin":
            # Core keeps the pin. Each later box of the run reads it, on each replay too.
            run.pin = await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.run.repository", **_CHECK_RETRIES),
                steps.read_pin,
                name,
            )
            return run.pin
        case "uses":
            start = operation["start"]
            try:
                await check_input(find_workflow(start["workflow"]), start["inputs"])
            except durable_exceptions.FatalError as error:
                start |= {"reason": str(error)}
            return await run_workflow_file(run, steps.get_step_name(operation), start)
        case "start":
            await check_input(find_workflow(name), operation["input"])
            return await find_workflow(name)._start(
                operation["input"],
                subject=operation["subject"],
                subject_key=operation["subject_key"],
                account_id=operation["account_id"],
            )
        case "replace":
            return await find_workflow(name)._replace(
                operation["input"],
                subject=operation["subject"],
                subject_key=operation["subject_key"],
                account_id=operation["account_id"],
            )
        # Each of these reads the run of the subject, and a replay can find another one. So
        # the read and the write are one checkpoint.
        case "cancel":
            workflow = find_workflow(name)
            return await DBOS.run_step_async(
                StepOptions(name=f"{name}.cancel", **_IO_RETRIES),
                partial(workflow._cancel, operation["subject"], failure=operation["failure"]),
            )
        case "answer":
            workflow = find_workflow(operation["kind"])
            return await DBOS.run_step_async(
                StepOptions(name=f"{workflow.kind}.answer"),
                partial(workflow._answer, operation["subject"], name, operation["message"]),
            )
        case "answer_gate":
            workflow = find_workflow(operation["kind"])

            async def answer_gate() -> None:
                async with step_session() as session:
                    await workflow._answer_gate(
                        session, operation["subject"], name, operation["reply"]
                    )

            return await DBOS.run_step_async(
                StepOptions(name=f"{workflow.kind}.answer_gate"), answer_gate
            )
        case op:
            raise durable_exceptions.FatalError(
                f"Druks does not know the operation {op} of the apps box. Run the same version "
                "of Druks in both."
            )


async def check_input(workflow: type[Workflow], input_: dict) -> None:
    """Refuse a start that names a user or a file that ``workflow`` cannot take. The box
    checked the rest of ``input_``."""
    if any(input_.get(name) for name in workflow._checked_inputs):
        await DBOS.run_step_async(
            StepOptions(name=f"{workflow.kind}.check_input", **_CHECK_RETRIES),
            steps.check_input,
            workflow.kind,
            input_,
        )


def find_workflow(kind: str) -> type[Workflow]:
    if workflow := registry.get_workflow(kind):
        return workflow
    raise durable_exceptions.FatalError(
        f"Druks has no workflow {kind}. Install the app or the file that declares it."
    )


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
