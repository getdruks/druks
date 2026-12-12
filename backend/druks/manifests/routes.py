"""The writes of the Workflows page, for an admin: the text of the Workflow file of a
workflow, a save and a remove. ``pages.get_workflow_routes`` gives the page."""

from fastapi import APIRouter, Body, Depends

from druks.accounts.dependencies import current_admin_account

from . import folder

router = APIRouter(
    prefix="/api/workflows/files",
    tags=["workflows"],
    dependencies=[Depends(current_admin_account)],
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
