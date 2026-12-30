"""The steps of a manifest file of the app server in web. The app server reads the row and fills the
templates, and core has the sandbox, the clients of the services and the sign-ins."""

from dbos import DBOS, StepOptions
from fastapi import HTTPException

from druks import registry
from druks.durable.engine import autocommit_session, step_session
from druks.durable.exceptions import FatalError
from druks.files import File
from druks.manifests import actions, steps
from druks.workflows import _IO_RETRIES, Workflow

from .instructions import ask_app_server, describe_files, set_workspace

# A read that can refuse. Another try of a refusal gives the same one.
CHECK_RETRIES: StepOptions = {
    **_IO_RETRIES,
    # ast-grep-ignore: rule-3 -- DBOS gives each error of the step.
    "should_retry": lambda error: not isinstance(error, FatalError),
}


async def run_script(run: Workflow, operation: dict, call: dict) -> dict:
    """Run the script of a step. The result holds what it printed, and the files that core
    stored for it, by the path that the script gave."""
    result = {"stdout": "", "files": {}}
    files = {}

    async def read_answer(stdout: str, stderr_end: str) -> list[File]:
        output = {"stdout": stdout, "stderr_end": stderr_end}
        answer = await ask_app_server(run, operation, call, "output", output=output)
        result["stdout"] = stdout
        files.update({path: File(path=path) for path in answer["files"]})
        return list(files.values())

    step_name = get_step_name(operation)
    set_workspace(run)
    async with autocommit_session():
        await steps.check_held_sign_ins(run, step_name, operation["grants"])
        await steps.run_script_in_box(run, step_name, operation, read_answer)
    return result | {"files": describe_files(files)}


async def call_service(run: Workflow, operation: dict) -> dict | None:
    """Do the ``call`` of a step, and return the answer of the client."""
    step_name = get_step_name(operation)
    failure = f"The step '{step_name}' of the workflow '{run.kind}'"
    if operation["once"]:
        await steps.check_not_called(run, step_name, operation["call"])
    _, signature = steps.find_method(operation["call"], failure)
    for name, value in operation["arguments"].items():
        steps.check_argument(operation["call"], signature, name, value, failure)
    async with autocommit_session():
        await steps.check_held_sign_ins(run, step_name, operation["grants"])
        return await steps.call_service(run, step_name, operation)


async def read_pin(repo: str) -> dict:
    """The commit of ``repo`` that each sandbox of a run works at."""
    async with autocommit_session():
        return await steps.get_pin(repo)


async def find_sign_ins(run: Workflow, operation: dict) -> dict:
    """The sign-ins of the user that a step acts as, or what that user must do."""
    async with step_session() as session:
        return await steps.find_user_sign_ins(
            session,
            run,
            get_step_name(operation),
            actor=operation["actor"],
            access=operation["access"],
            username=operation["username"],
        )


def find_workflow(kind: str) -> type[Workflow]:
    if workflow := registry.get_workflow(kind):
        return workflow
    raise FatalError(f"Druks has no workflow {kind}. Install the app or the file that declares it.")


async def check_start_input(workflow: type[Workflow], input_: dict) -> None:
    """Refuse a start that names a user or a file that ``workflow`` cannot take. The app server
    checked the rest of ``input_``."""
    types = workflow._checked_inputs
    if any(input_.get(name) for name, type_ in types.items() if type_ in ("user", "file")):
        await DBOS.run_step_async(
            StepOptions(name=f"{workflow.kind}.check_input", **CHECK_RETRIES),
            check_input,
            workflow.kind,
            input_,
        )


async def check_input(kind: str, input_: dict) -> None:
    """Refuse a start of the workflow ``kind`` with a user who cannot use its app, or with a
    file that its app does not have. The app server checked the rest of ``input_``."""
    workflow = registry.get_workflow(kind)
    app = registry.get_app(workflow.app) if workflow.app else None
    try:
        async with step_session() as session:
            await actions.check_users_and_files(session, app, workflow._checked_inputs, input_)
    except HTTPException as error:
        raise FatalError(error.detail) from error


async def check_values(run: Workflow, values: list[dict]) -> list[dict]:
    """``values``, the users and the files that a step writes, each with the ``refusal`` of
    web, or None for a value that the app of ``run`` can take."""
    app = registry.get_app(run.app)
    checked = []
    async with step_session() as session:
        for entry in values:
            name, refusal = entry["name"], None
            try:
                await actions.check_users_and_files(
                    session, app, {name: entry["type"]}, {name: entry["value"]}
                )
            except HTTPException as error:
                refusal = error.detail
            checked.append(entry | {"refusal": refusal})
    return checked


def get_step_name(operation: dict) -> str:
    return operation["name"].removeprefix("step.")
