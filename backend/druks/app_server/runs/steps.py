"""The steps of a manifest file of the app server in web. The app server reads the row and fills the
templates, and core has the sandbox, the clients of the services and the sign-ins."""

from fastapi import HTTPException

from druks import registry
from druks.durable.engine import autocommit_session, step_session
from druks.files import File
from druks.manifests import actions, steps
from druks.workflows import Workflow

from .instructions import ask_app_server, describe_files, set_workspace


async def run_script(run: Workflow, operation: dict) -> dict:
    """Run the script of a step. The result holds what it printed, and the files that core
    stored for it, by the path that the script gave."""
    result = {"stdout": "", "files": {}}
    files = {}

    async def list_new_files(stdout: str, stderr_end: str) -> list[File]:
        output = {"stdout": stdout, "stderr_end": stderr_end}
        answer = await ask_app_server(run, operation, "output", output=output)
        result["stdout"] = stdout
        files.update({path: File(path=path) for path in answer["files"]})
        return list(files.values())

    step_name = get_step_name(operation)
    set_workspace(run)
    async with autocommit_session():
        await steps.check_held_sign_ins(run, step_name, operation["grants"])
        await steps.run_script_in_box(run, step_name, operation, list_new_files)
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


async def read_pinned_commit(repo: str) -> dict:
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


async def check_written_values(run: Workflow, values: list[dict]) -> list[dict]:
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
