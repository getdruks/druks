"""The apps of an app server in web, where DBOS runs their workflows. The app server runs the
steps."""

import asyncio
import importlib.util
import logging
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from functools import partial
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import MappingProxyType, ModuleType

from blinker import signal
from dbos import DBOS, StepOptions
from dbos import error as dbos_error
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, workflows
from druks.accounts.dependencies import current_account
from druks.apps import App
from druks.apps.loader import mount
from druks.chat.dependencies import current_conversation
from druks.durable import exceptions as durable_exceptions
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.manifests import spec, watchers
from druks.manifests import steps as file_steps
from druks.manifests.constants import MAX_HOPS
from druks.notifications.exceptions import InvalidChoiceError
from druks.sandbox.datastructures import Sandbox
from druks.services import Connection
from druks.user_settings.models import SettingsOverride

from . import instructions, pages, steps
from .actions import do_actions
from .calls import to_json_value
from .client import AppServerClient
from .copies import read_current
from .errors import dump_error, load_error
from .events import connect_events
from .exceptions import AppServerDownError
from .packages import find_frontend
from .routes import join_openapi, make_router
from .schemas import AnyInput
from .webhooks import declare_webhook

logger = logging.getLogger(__name__)


def declare_apps(
    app_server: AppServerClient,
    manifest: dict,
    package_folders: Sequence[Path] = (),
    package_changes: Mapping[str, datetime] = MappingProxyType({}),
) -> None:
    """Make the App class of each app of ``manifest`` that loaded in ``app_server``, its
    webhooks, and the Workflow class of each workflow, and listen to the events that they take.
    ``package_folders`` holds the files of the packages of the app server, for their frontends,
    and ``package_changes`` the time when the code of each module there changed.
    ``register_workflows()`` then gives the workflows to DBOS."""
    for app in manifest["apps"]:
        if app["status"] != "loaded":
            continue
        # The code of the app is only in the app server. Its package here is only in memory, so
        # Druks finds no module under it.
        package = f"druks_app_server_{app['name']}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
        app_class = type(
            app["name"],
            (App,),
            {
                "name": app["name"],
                "package": package,
                "app_server": app_server,
                "icon": app["icon"],
                "description": app["description"],
                "has_app_file": app["has_app_file"],
                "_app_server_changed_at": package_changes.get(app["python"]),
                # The app server does not know the guest of a chat, so a guest can use no action.
                "guest_operations": [],
                "_app_server_sign_in_events": app["sign_in_events"],
                "_app_server_settings": app["settings"],
                "_app_server_form_types": app["form_types"],
                "_app_server_subscriber_events": [
                    taken["topic"] for taken in app["subscriptions"] if taken["is_python"]
                ],
                "get_routers": classmethod(partial(_get_routers, app)),
                "on_startup": classmethod(_set_held_timers),
                "frontend_dist": classmethod(
                    partial(_get_frontend, find_frontend(package_folders, app["package"]))
                ),
                **pages.declare_pages(app),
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
            declare_workflow(app_server, workflow, {"__module__": f"{package}.workflows"})
        for webhook in app["webhooks"]:
            declare_webhook(app_class, webhook)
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
            "_app_server_sign_in_events": workflow["sign_in_events"],
            **instructions.declare_services(workflow["services"]),
        }
        declare_workflow(app_server, workflow, owner)
    connect_events(manifest)


def _get_routers(manifest: dict, app: type[App], modules: list[ModuleType]) -> list[APIRouter]:
    return [
        pages.make_page_router(app),
        # Core keeps the bytes of an upload.
        app._get_upload_routes(),
        *pages.make_board_routers(app),
        make_router(app.app_server, manifest["routes"], app),
    ]


def _get_frontend(dist: Path | None, app: type[App]) -> Path | None:
    return dist


async def _set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an app of an app server."""
    await file_steps.enqueue_held_timers(await app.app_server.list_held_timers(app.name))


def connect_app_server(
    api: FastAPI,
    app_server: AppServerClient,
    manifest: dict,
    package_folders: Sequence[Path] = (),
    package_changes: Mapping[str, datetime] = MappingProxyType({}),
) -> None:
    """Give web the apps and the workflows of ``app_server``, and put the routes of the apps on
    ``api``. Call it before ``create_mcp_app()``, which reads the routes, and before
    ``Run.list_changed``, which cancels the runs of a workflow that web does not know."""
    declare_apps(app_server, manifest, package_folders, package_changes)
    watchers.configure_app_server(app_server)
    # No app can have the name "workflows".
    documents = {"workflows": manifest["openapi"]}
    for app in manifest["apps"]:
        if app["status"] == "loaded":
            mount(api, registry.get_app(app["name"]), [])
            documents[app["name"]] = app["openapi"]
    join_openapi(api, documents)
    api.include_router(
        make_router(app_server, manifest["routes"], None),
        dependencies=[Depends(current_account), Depends(current_conversation)],
    )


def declare_workflow(app_server: AppServerClient, workflow: dict, owner: dict) -> None:
    """Make the Workflow class of ``workflow``. ``owner`` holds the attribute that says
    which app has it."""
    name = workflow["kind"].rpartition(".")[2]
    file = workflow["file"]
    if file:
        steps = [spec.WorkflowStep.model_validate(step) for step in file["steps"]]
        file = file | {"steps": steps}
    type(
        name,
        (workflows.Workflow,),
        {
            **owner,
            "kind": name,
            "app_server": app_server,
            "run_multistep": run_in_app_server,
            # The class of the input is in the app server, which checks the input at the first call.
            "_run_input_model": AnyInput if workflow["input_schema"] else None,
            "_runs_wait_in_line": workflow["runs_wait_in_line"],
            "steps_reuse_sandbox": workflow["steps_reuse_sandbox"],
            "sandbox": get_sandbox(workflow),
            "_fingerprint": workflow["fingerprint"],
            "_max_depth": MAX_HOPS if workflow["fingerprint"] else 0,
            "_checked_inputs": workflow["checked_inputs"],
            "_app_server_settings": workflow["settings"],
            **({"subject": Connection} if workflow["is_on_sign_in"] else {}),
            "_app_server_row": workflow["row"],
            "_app_server_file": file,
            "text_answers": workflow["text_answers"],
            "list_changed_fields": classmethod(_list_changed_fields),
            "every": workflow["every"],
            **(
                {
                    "schedule.tick": list_tick_starts,
                    "dispatch": classmethod(file_steps.run_tick),
                }
                if workflow["ticks_on_rows"]
                else {}
            ),
            **({"schedule.time": list_timer_starts} if workflow["has_timers"] else {}),
        },
    )
    if workflow["acts_as_user"]:
        signal("oauth.apps_changed").connect(file_steps.continue_waiting_runs)


async def _list_changed_fields(
    workflow: type[workflows.Workflow], session: AsyncSession, **approval: object
) -> dict[str, str]:
    """Ask the app server, which has the row. Without its answer nobody can approve, and the
    question stays open."""
    try:
        return await workflow.app_server.list_changed_fields(workflow.kind, approval)
    except AppServerDownError as error:
        raise InvalidChoiceError(
            f"The app {workflow.app} does not answer now, and your answer is not saved. Try "
            "again in a minute."
        ) from error
    except durable_exceptions.FatalError as error:
        raise InvalidChoiceError(str(error)) from error


@workflows.step(name="schedule.time")
async def list_timer_starts(
    self: workflows.Workflow, row_id: int, time: datetime, account_id: str | None
) -> list[dict]:
    """Ask the app server what the timer of the row starts, as ``manifests.steps.list_timer_starts``
    says. A timer that gets no answer fails, and Druks does not set it again."""
    timer = {"row_id": row_id, "time": time.isoformat(), "account_id": account_id}
    try:
        return await file_steps.name_accounts(
            await self.app_server.list_timer_starts(self.kind, timer)
        )
    except (AppServerDownError, durable_exceptions.FatalError) as error:
        logger.error(
            "The timer of %s at %s started no run on the row %d: %s",
            self.kind,
            timer["time"],
            row_id,
            error,
        )
        raise


@workflows.step(name="schedule.tick")
async def list_tick_starts(self: workflows.Workflow) -> dict:
    """Ask the app server for the rows of a tick, and list what it starts, as
    ``manifests.steps.list_tick_starts`` says. A row that a person removes after the answer
    of the app server still gets its run."""
    return await file_steps.check_tick_rows(await self.app_server.read_tick_rows(self.kind))


def get_sandbox(workflow: dict) -> Sandbox:
    if declared := workflow["sandbox"]:
        # A sandbox with no script text reads a file, and the file is only in the app server.
        return Sandbox(**declared | {"script": declared["script"] or "\n"})
    return workflows.Workflow.sandbox


# An input can have any name, also ``self``.
async def run_in_app_server(self: workflows.Workflow, /, **_input) -> object:
    """The body of each workflow of an app server: call the app server for one operation after
    another, until the run ends."""

    async def read_context() -> dict:
        async with step_session() as session:
            run = await session.get_one(Run, self.workflow_id)
            since = await run.get_since()
            return {
                "settings": await SettingsOverride.get_workflow_overrides(session, self.kind),
                "first_overrides": await SettingsOverride.get_app_overrides(session, self.app),
                "started_at": (await run.get_first_started_at()).isoformat(),
                "since": since.isoformat() if since else None,
                "timezone": self.account.local_timezone,
            }

    # One read for the whole run: a setting that changes later does not change the run.
    context = await DBOS.run_step_async(
        StepOptions(name="run.context", **workflows._IO_RETRIES), read_context
    )
    self.pin = None
    call = {
        "run": {"kind": self.kind},
        "subject": self._subject,
        "account_id": self.account_id,
        "input": self.input.model_dump(mode="json") if self.input else {},
        **context,
    }
    history = []
    while True:
        _use_current_class(self)
        answer = await DBOS.run_step_async(
            StepOptions(name=f"{self.kind}.{len(history)}", preemptible=True),
            take_step,
            self,
            call | {"history": history},
        )
        _use_current_class(self)
        results = await do_actions(answer.pop("actions", []))
        if refusals := [result["refusal"] for result in results if "refusal" in result]:
            await save_error(self, len(history), refusals[0])
            raise load_error("", refusals[0])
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


def _use_current_class(run: workflows.Workflow) -> None:
    """Give ``run`` the class that web has now. An install can put a new one in place while
    the run waits or calls the app server, and the app server runs the new code, which needs its own
    sandbox and settings."""
    # None when the new version has no such workflow. The app server then refuses the next call.
    if workflow := registry.get_workflow(run.kind):
        run.__class__ = workflow


async def answer_operation(run: workflows.Workflow, operation: dict, call: dict) -> dict:
    """Do ``operation`` and return its entry in the history, with its ``result`` or its
    ``error``. ``call`` is the call that the app server answered with it. The error is a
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
    return entry | {"error": await save_error(run, operation["position"], saved)}


async def save_error(run: workflows.Workflow, position: int, error: dict) -> dict:
    """Save as a checkpoint that core refused or failed at ``position``. A retry of the run
    then starts there."""

    async def save() -> dict:
        return error

    return await DBOS.run_step_async(StepOptions(name=f"{run.kind}.{position}.error"), save)


async def do_operation(run: workflows.Workflow, operation: dict, call: dict) -> object:
    """Do what the body of ``run`` asked for, as a workflow of web does it."""
    name = operation["name"]
    match operation["op"]:
        case "gate":
            return await workflows._park(
                run,
                name,
                input_request=operation["input_request"],
                ttl_seconds=operation["ttl_seconds"],
                tells_on_wait=operation["tells_on_wait"],
                # The app server has the class of the reply, and checks it.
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
        case "values":
            return await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{name}.values", **workflows._IO_RETRIES),
                steps.check_values,
                run,
                operation["values"],
            )
        case "agent":
            run.agent_id = await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.run.agent"), file_steps.find_agent, run.kind, name
            )
            await file_steps.record_agent(run, operation["input_lines"])
            return run.agent_id
        case "pin":
            # Core keeps the pin. Each later box of the run reads it, on each replay too.
            run.pin = await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.run.repository", **steps.CHECK_RETRIES),
                steps.read_pin,
                name,
            )
            return run.pin
        case "uses":
            start = operation["start"]
            try:
                await steps.check_start_input(
                    steps.find_workflow(start["workflow"]), start["inputs"]
                )
            except durable_exceptions.FatalError as error:
                start |= {"reason": str(error)}
            return await file_steps.run_workflow_file(run, steps.get_step_name(operation), start)
        case "start":
            await steps.check_start_input(steps.find_workflow(name), operation["input"])
            return await steps.find_workflow(name)._start(
                operation["input"],
                subject=operation["subject"],
                subject_key=operation["subject_key"],
                account_id=operation["account_id"],
            )
        case "replace":
            return await steps.find_workflow(name)._replace(
                operation["input"],
                subject=operation["subject"],
                subject_key=operation["subject_key"],
                account_id=operation["account_id"],
            )
        # Each of these reads the run of the subject, and a replay can find another one. So
        # the read and the write are one checkpoint.
        case "cancel":
            workflow = steps.find_workflow(name)
            return await DBOS.run_step_async(
                StepOptions(name=f"{name}.cancel", **workflows._IO_RETRIES),
                partial(workflow._cancel, operation["subject"], failure=operation["failure"]),
            )
        case "answer":
            workflow = steps.find_workflow(operation["kind"])
            return await DBOS.run_step_async(
                StepOptions(name=f"{workflow.kind}.answer"),
                partial(workflow._answer, operation["subject"], name, operation["message"]),
            )
        case "answer_gate":
            workflow = steps.find_workflow(operation["kind"])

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
                f"Druks does not know the operation {op} of the app server. Run the same version "
                "of Druks in both."
            )


async def take_step(run: workflows.Workflow, call: dict) -> dict:
    """The next answer of the app server to ``run``, after the tries that its step has. The
    waits between them are those of a step in web."""
    tries = 0
    while True:
        answer = await run.app_server.take_step(
            run.workflow_id, call, partial(read_current, run, call)
        )
        if answer["op"] != "error" or not answer["retryable"] or tries == answer["retries"]:
            return answer
        await asyncio.sleep(2**tries)
        tries += 1
