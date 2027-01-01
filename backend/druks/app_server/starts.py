"""The workflow that the app server names, and the check of its start, in web. Core has the users
and the files."""

from dbos import DBOS, StepOptions
from fastapi import HTTPException

from druks import registry
from druks.durable.engine import step_session
from druks.durable.exceptions import FatalError
from druks.manifests import actions
from druks.workflows import _IO_RETRIES, Workflow

# A read that can refuse. Another try of a refusal gives the same one.
CHECK_RETRIES: StepOptions = {
    **_IO_RETRIES,
    # ast-grep-ignore: rule-3 -- DBOS gives each error of the step.
    "should_retry": lambda error: not isinstance(error, FatalError),
}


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
            _check_users_and_files,
            workflow.kind,
            input_,
        )


async def check_listed_start(start: dict) -> dict:
    """``start``, a start that a file listed, with the ``reason`` when core refuses its input."""
    if "reason" not in start:
        try:
            await check_start_input(find_workflow(start["workflow"]), start["inputs"])
        except FatalError as error:
            return start | {"reason": str(error)}
    return start


async def _check_users_and_files(kind: str, input_: dict) -> None:
    """Refuse a start of the workflow ``kind`` with a user who cannot use its app, or with a
    file that its app does not have. The app server checked the rest of ``input_``."""
    workflow = registry.get_workflow(kind)
    app = registry.get_app(workflow.app) if workflow.app else None
    try:
        async with step_session() as session:
            await actions.check_users_and_files(session, app, workflow._checked_inputs, input_)
    except HTTPException as error:
        raise FatalError(error.detail) from error
