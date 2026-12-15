"""The writes of the Workflows page, for an admin: the text of the Workflow file of a
workflow, its check, a save and a remove. ``pages.get_workflow_routes`` gives the page."""

from fastapi import APIRouter, Body, Depends

from druks.accounts.dependencies import current_admin_account
from druks.api.schemas import WorkflowCheck, WorkflowProblem

from . import folder
from .exceptions import ManifestError

router = APIRouter(
    prefix="/api/workflows/files",
    tags=["workflows"],
    dependencies=[Depends(current_admin_account)],
)


@router.post("/check", response_model=WorkflowCheck, response_model_by_alias=True)
async def check_workflow_file(text: str = Body(...), file: str = Body("")) -> WorkflowCheck:
    """The problems of ``text`` as the file ``file``, or as a new file, each at its line,
    and the workflow that it declares when it has none."""
    if file:
        # The check writes ``text`` under the name ``file``, so that name must be a file of
        # the folder.
        folder.get_file(file)
    try:
        workflow = await folder.check_workflow(text, file)
    except ManifestError as error:
        problems = [
            WorkflowProblem.model_validate(one) for one in folder.list_problems(text, error)
        ]
        return WorkflowCheck(problems=problems, manifest=None)
    return WorkflowCheck(
        problems=[], manifest=workflow.model_dump(by_alias=True, exclude_defaults=True)
    )


@router.get("/{file_name}")
async def read_workflow_file(file_name: str) -> dict[str, str]:
    return {"text": folder.read_file(file_name)}


@router.post("", status_code=201)
async def create_workflow_file(text: str = Body(..., embed=True)) -> dict[str, str]:
    return {"file": await folder.create_file(text)}


@router.put("/{file_name}")
async def update_workflow_file(file_name: str, text: str = Body(..., embed=True)) -> dict[str, str]:
    await folder.update_file(file_name, text)
    return {"file": file_name}


@router.delete("/{file_name}", status_code=204)
async def delete_workflow_file(file_name: str) -> None:
    await folder.remove_file(file_name)
