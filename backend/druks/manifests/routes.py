"""The Workflows page for each account, and the manifest files for an admin."""

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Request

from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.settings import get_settings

from . import events, folder, schemas, workflow_map, workflow_pages
from .exceptions import ManifestError

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.get("")
async def list_workflows(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowList:
    files = await workflow_pages.list_files(account)
    return schemas.WorkflowList(workflows=await workflow_pages.list_rows(session, account, files))


@router.get("/map")
async def read_workflow_map(
    session: SessionDep, account: Account = Depends(current_admin_account)
) -> dict[str, schemas.WorkflowMapPart]:
    return await workflow_map.get_workflow_map(session, account)


@router.get("/events", dependencies=[Depends(current_admin_account)])
async def list_workflow_events(session: SessionDep) -> dict[str, schemas.WorkflowEventChoice]:
    return await events.list_events(session, await folder.read_manifests())


@router.get("/watchers", dependencies=[Depends(current_admin_account)])
async def list_watchers(session: SessionDep) -> list[schemas.WatcherRow]:
    return await workflow_pages.list_watchers(session, await folder.read_manifests())


@router.post("/files/check", dependencies=[Depends(current_admin_account)])
async def check_workflow_file(
    text: str = Body(...), file: str | None = Body(None)
) -> schemas.WorkflowCheck:
    try:
        manifest = await folder.check_workflow(text, file)
    except ManifestError as error:
        return schemas.WorkflowCheck.model_validate(
            {
                "problems": folder.list_problems(text, error),
                "manifest": None,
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
            "step_files": step_files,
            "timezone": get_settings().timezone,
            "replaced_watchers": await asyncio.to_thread(folder.list_replaced_watchers, manifest),
            "other_changed_files": await asyncio.to_thread(folder.list_other_changed_files, file),
        }
    )


@router.get("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def read_workflow_file(file_name: str, duplicate: bool = False) -> schemas.WorkflowFile:
    """The file, or with ``duplicate`` the text for a new workflow with another name."""
    # The time comes first, so that a change during the read makes the save of it fail.
    changed_at = folder.get_changed_at(file_name)
    # ``read_text`` drops the line ends of Windows, and an edit keeps them.
    text = folder.get_file(file_name).read_bytes().decode("utf-8")
    kind, name = folder.get_identity(text)
    if duplicate:
        if kind != "Workflow" or not name:
            raise ManifestError("Select a Workflow file with a name.")
        name = f"{name}-copy"
        text = folder.replace_name(text, name)
    return schemas.WorkflowFile(text=text, kind=kind, name=name, changed_at=changed_at)


@router.post("/files", status_code=201, dependencies=[Depends(current_admin_account)])
async def create_workflow_file(
    request: Request, text: str = Body(..., embed=True)
) -> dict[str, str]:
    return {"file": await folder.create_file(request.app, text)}


@router.put("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def update_workflow_file(
    request: Request,
    file_name: str,
    text: str = Body(...),
    changed_at: datetime = Body(..., alias="changedAt"),
) -> dict[str, str]:
    await folder.update_file(request.app, file_name, text, changed_at)
    return {"file": file_name}


@router.delete("/files/{file_name}", status_code=204, dependencies=[Depends(current_admin_account)])
async def delete_workflow_file(request: Request, file_name: str) -> None:
    await folder.remove_file(request.app, file_name)


@router.get("/watchers/{name}", dependencies=[Depends(current_admin_account)])
async def read_watcher(name: str) -> schemas.WorkflowFile:
    """The file of a watcher that comes with a service, which an admin reads and copies."""
    path = await asyncio.to_thread(folder.get_watcher_file, name)
    changed_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    text = path.read_bytes().decode("utf-8")
    return schemas.WorkflowFile(text=text, kind="Watcher", name=name, changed_at=changed_at)


@router.get("/{name}/runs")
async def read_workflow_runs(
    name: str,
    session: SessionDep,
    before: Annotated[str, Query(description="Only the runs before this run.")],
    account: Account = Depends(current_account),
) -> schemas.WorkflowRunPage:
    return await workflow_pages.get_runs(session, account, name, before)


# The last route, because its path also matches ``/map``, ``/events`` and ``/watchers``.
@router.get("/{name}")
async def read_workflow(
    name: str, session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowDetail:
    return await workflow_pages.get_workflow(session, account, name)
