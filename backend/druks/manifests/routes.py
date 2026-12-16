"""The Workflows page for each account, and the manifest files for an admin."""

import asyncio

import yaml
from fastapi import APIRouter, Body, Depends

from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep

from . import events, folder, schemas, workflow_map, workflow_pages
from .check import UniqueKeyLoader
from .exceptions import ManifestError

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.get("")
async def list_workflows(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowList:
    files = await workflow_pages.list_files(account)
    return schemas.WorkflowList(
        workflows=await workflow_pages.list_rows(
            session, account, [file for file in files if file["workflow"]]
        ),
        invalid=[file["file"] for file in files if not file["workflow"]],
    )


@router.get("/map")
async def read_workflow_map(
    session: SessionDep, account: Account = Depends(current_admin_account)
) -> dict[str, schemas.WorkflowMapPart]:
    return await workflow_map.get_workflow_map(session, account)


@router.get("/events", dependencies=[Depends(current_admin_account)])
async def list_workflow_events() -> dict[str, schemas.WorkflowEventChoice]:
    manifests, _ = await asyncio.to_thread(folder.read_folder)
    return events.list_events(manifests)


@router.post("/files/event", dependencies=[Depends(current_admin_account)])
async def change_workflow_event(text: str = Body(...), event: str = Body(...)) -> dict[str, str]:
    """The text with ``event`` as the only start of its workflow. It saves nothing."""
    if event not in await list_workflow_events():
        raise ManifestError("Druks has no such event. Select an event from the list.")
    runs = yaml.safe_dump({"onEvent": {event: {}}}, default_flow_style=True, width=1000)
    return {"text": folder.replace_value(text, "runs", runs.strip())}


@router.post("/files/check", dependencies=[Depends(current_admin_account)])
async def check_workflow_file(
    text: str = Body(...), file: str | None = Body(None)
) -> schemas.WorkflowCheck:
    try:
        manifest = await folder.check_workflow(text, file)
    except ManifestError as error:
        try:
            root = yaml.load(text, Loader=UniqueKeyLoader)
            can_pick = type(root) is dict and root.get("kind") == "Workflow"
        except (yaml.YAMLError, RecursionError):
            can_pick = False
        return schemas.WorkflowCheck.model_validate(
            {
                "problems": folder.list_problems(text, error),
                "manifest": None,
                "can_pick_event": can_pick,
                "step_files": [],
            }
        )
    step_files = []
    if manifest.kind == "Workflow":
        step_files = await asyncio.to_thread(folder.list_step_files, manifest)
    return schemas.WorkflowCheck.model_validate(
        {
            "problems": [],
            "manifest": manifest.model_dump(by_alias=True, exclude_defaults=True),
            "can_pick_event": manifest.kind == "Workflow",
            "step_files": step_files,
        }
    )


@router.get("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def read_workflow_file(file_name: str, duplicate: bool = False) -> schemas.WorkflowFile:
    """The file, or with ``duplicate`` the text for a new workflow with another name."""
    text = folder.get_file(file_name).read_text()
    kind, name = folder.get_identity(text)
    if duplicate:
        if kind != "Workflow" or not name:
            raise ManifestError("Select a Workflow file with a name.")
        name = f"{name}-copy"
        text = folder.replace_value(text, "name", name)
    return schemas.WorkflowFile(
        text=text, kind=kind, name=name, changed_at=folder.get_changed_at(file_name)
    )


@router.post("/files", status_code=201, dependencies=[Depends(current_admin_account)])
async def create_workflow_file(text: str = Body(..., embed=True)) -> dict[str, str]:
    return {"file": await folder.create_file(text)}


@router.put("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def update_workflow_file(file_name: str, text: str = Body(..., embed=True)) -> dict[str, str]:
    await folder.update_file(file_name, text)
    return {"file": file_name}


@router.delete("/files/{file_name}", status_code=204, dependencies=[Depends(current_admin_account)])
async def delete_workflow_file(file_name: str) -> None:
    await folder.remove_file(file_name)


# The last route, because its path also matches ``/map`` and ``/events``.
@router.get("/{name}")
async def read_workflow(
    name: str, session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowDetail:
    return await workflow_pages.get_workflow(session, account, name)
