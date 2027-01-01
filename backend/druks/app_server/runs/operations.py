"""The run of a workflow of an app server in web. The app server runs the body, and core does the
operations that the body asks for."""

import asyncio
from functools import partial

from dbos import DBOS, StepOptions
from dbos import error as dbos_error

from druks import registry, workflows
from druks.app_server import starts
from druks.app_server.actions import do_actions
from druks.app_server.calls import to_json_value
from druks.app_server.copies import read_current_fields
from druks.app_server.errors import dump_error, load_error
from druks.durable import exceptions as durable_exceptions
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.manifests import steps as file_steps
from druks.user_settings.models import SettingsOverride

from . import instructions, steps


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
    history = []
    # The ``StepRequest`` of each call. A question about an operation sends it again.
    self._request = {
        "run": {"kind": self.kind},
        "subject": self._subject,
        "account_id": self.account_id,
        "input": self.input.model_dump(mode="json") if self.input else {},
        **context,
        "history": history,
    }
    while True:
        _use_current_class(self)
        answer = await DBOS.run_step_async(
            StepOptions(name=f"{self.kind}.{len(history)}", preemptible=True),
            request_next_answer,
            self,
            self._request,
        )
        _use_current_class(self)
        results = await do_actions(answer.pop("actions", []))
        if refusals := [result["refusal"] for result in results if "refusal" in result]:
            await save_operation_error(self, len(history), refusals[0])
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
                answer = await answer_operation(self, answer)
        history.append(answer)


def _use_current_class(run: workflows.Workflow) -> None:
    """Give ``run`` the class that web has now. An install can put a new one in place while
    the run waits or calls the app server, and the app server runs the new code, which needs its own
    sandbox and settings."""
    # None when the new version has no such workflow. The app server then refuses the next call.
    if workflow := registry.get_workflow(run.kind):
        run.__class__ = workflow


async def answer_operation(run: workflows.Workflow, operation: dict) -> dict:
    """Do ``operation`` and return its entry in the history, with its ``result`` or its
    ``error``. The error is a checkpoint, which a retry of the run reads."""
    entry = {key: operation[key] for key in ("op", "position", "name")}
    try:
        return entry | {"result": to_json_value(await do_operation(run, operation))}
    except dbos_error.DBOSUnexpectedStepError:
        # The replay of the run itself does not fit. The body cannot repair that.
        raise
    except dbos_error.DBOSMaxStepRetriesExceeded as error:
        # The last failure says why the operation stops.
        saved = dump_error(error.errors[-1])
    except Exception as error:  # noqa: BLE001 — the body gets each error, as in web
        saved = dump_error(error)
    return entry | {"error": await save_operation_error(run, operation["position"], saved)}


async def save_operation_error(run: workflows.Workflow, position: int, error: dict) -> dict:
    """Save as a checkpoint that core refused or failed at ``position``. A retry of the run
    then starts there."""

    async def save() -> dict:
        return error

    return await DBOS.run_step_async(StepOptions(name=f"{run.kind}.{position}.error"), save)


async def request_next_answer(run: workflows.Workflow, request: dict) -> dict:
    """The next answer of the app server to ``run``, after the tries that its step has. The
    waits between them are those of a step in web."""
    tries = 0
    while True:
        answer = await run.app_server.send_step_request(
            run.workflow_id, request, partial(read_current_fields, run, request)
        )
        if answer["op"] != "error" or not answer["retryable"] or tries == answer["retries"]:
            return answer
        await asyncio.sleep(2**tries)
        tries += 1


async def do_operation(run: workflows.Workflow, operation: dict) -> object:
    """Do what the body of ``run`` asked for, as a workflow of web does it."""
    op = operation["op"]
    if op not in _OPERATIONS:
        raise durable_exceptions.FatalError(
            f"Druks does not know the operation {op} of the app server. Run the same version "
            "of Druks in both."
        )
    return await _OPERATIONS[op](run, operation)


async def _park_at_gate(run: workflows.Workflow, operation: dict) -> dict:
    return await workflows._park(
        run,
        operation["name"],
        input_request=operation["input_request"],
        ttl_seconds=operation["ttl_seconds"],
        tells_on_wait=operation["tells_on_wait"],
        # The app server has the class of the reply, and checks it.
        read_reply=lambda payload: {"answered_by": "", **payload},
    )


async def _wait(run: workflows.Workflow, operation: dict) -> dict:
    return await run.wait(
        operation["name"], label=operation["label"], ttl_seconds=operation["ttl_seconds"]
    )


async def _sleep(run: workflows.Workflow, operation: dict) -> bool:
    return await run.sleep(operation["seconds"], label=operation["label"], until=operation["until"])


async def _report(run: workflows.Workflow, operation: dict) -> None:
    await run.report(operation["blocks"])


async def _get_cost(run: workflows.Workflow, _operation: dict) -> float:
    return await run.get_cost()


async def _get_duration(run: workflows.Workflow, _operation: dict) -> float:
    return (await run.get_duration()).total_seconds()


async def _run_script(run: workflows.Workflow, operation: dict) -> dict:
    options = StepOptions(name=f"{run.kind}.{operation['name']}", preemptible=True)
    return await DBOS.run_step_async(options, steps.run_script, run, operation)


async def _call_service(run: workflows.Workflow, operation: dict) -> dict | None:
    options = StepOptions(name=f"{run.kind}.{operation['name']}", preemptible=True)
    return await DBOS.run_step_async(options, steps.call_service, run, operation)


async def _find_sign_ins(run: workflows.Workflow, operation: dict) -> dict:
    options = StepOptions(name=f"{run.kind}.{operation['name']}.actor")
    return await DBOS.run_step_async(options, steps.find_sign_ins, run, operation)


async def _check_written_values(run: workflows.Workflow, operation: dict) -> list[dict]:
    options = StepOptions(name=f"{run.kind}.{operation['name']}.values", **workflows._IO_RETRIES)
    return await DBOS.run_step_async(options, steps.check_written_values, run, operation["values"])


async def _set_agent(run: workflows.Workflow, operation: dict) -> str:
    options = StepOptions(name=f"{run.kind}.run.agent")
    run.agent_id = await DBOS.run_step_async(
        options, file_steps.find_agent, run.kind, operation["name"]
    )
    await file_steps.record_agent(run, operation["input_lines"])
    return run.agent_id


async def _pin_repository(run: workflows.Workflow, operation: dict) -> dict:
    # Core keeps the pin. Each later box of the run reads it, on each replay too.
    options = StepOptions(name=f"{run.kind}.run.repository", **starts.CHECK_RETRIES)
    run.pin = await DBOS.run_step_async(options, steps.read_pinned_commit, operation["name"])
    return run.pin


async def _run_workflow_file(run: workflows.Workflow, operation: dict) -> dict:
    start = await starts.check_listed_start(operation["start"])
    return await file_steps.run_workflow_file(run, steps.get_step_name(operation), start)


async def _start_workflow(_run: workflows.Workflow, operation: dict) -> str:
    kind = operation["name"]
    await starts.check_start_input(starts.find_workflow(kind), operation["input"])
    # An install can put a new class in place during the check.
    return await starts.find_workflow(kind)._start(
        operation["input"],
        subject=operation["subject"],
        subject_key=operation["subject_key"],
        account_id=operation["account_id"],
    )


async def _replace_run(_run: workflows.Workflow, operation: dict) -> str:
    return await starts.find_workflow(operation["name"])._replace(
        operation["input"],
        subject=operation["subject"],
        subject_key=operation["subject_key"],
        account_id=operation["account_id"],
    )


# Each of the next three reads the run of the subject, and a replay can find another one. So
# the read and the write are one checkpoint.
async def _cancel_runs(_run: workflows.Workflow, operation: dict) -> None:
    workflow = starts.find_workflow(operation["name"])
    options = StepOptions(name=f"{workflow.kind}.cancel", **workflows._IO_RETRIES)
    await DBOS.run_step_async(
        options, workflow._cancel, operation["subject"], failure=operation["failure"]
    )


async def _answer_wait(_run: workflows.Workflow, operation: dict) -> None:
    workflow = starts.find_workflow(operation["kind"])
    options = StepOptions(name=f"{workflow.kind}.answer")
    await DBOS.run_step_async(
        options, workflow._answer, operation["subject"], operation["name"], operation["message"]
    )


async def _answer_gate(_run: workflows.Workflow, operation: dict) -> None:
    workflow = starts.find_workflow(operation["kind"])

    async def answer() -> None:
        async with step_session() as session:
            await workflow._answer_gate(
                session, operation["subject"], operation["name"], operation["reply"]
            )

    await DBOS.run_step_async(StepOptions(name=f"{workflow.kind}.answer_gate"), answer)


_OPERATIONS = {
    "gate": _park_at_gate,
    "instruction": instructions.run_instruction,
    "wait": _wait,
    "sleep": _sleep,
    "report": _report,
    "cost": _get_cost,
    "duration": _get_duration,
    "run": _run_script,
    "call": _call_service,
    "sign_ins": _find_sign_ins,
    "values": _check_written_values,
    "agent": _set_agent,
    "pin": _pin_repository,
    "uses": _run_workflow_file,
    "start": _start_workflow,
    "replace": _replace_run,
    "cancel": _cancel_runs,
    "answer": _answer_wait,
    "answer_gate": _answer_gate,
}
