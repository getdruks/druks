"""The Workflows page for each account, and the manifest files for an admin."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query

from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep

from . import events, schemas, workflow_pages
from .folder import ManifestFolder
from .workflow_map import WorkflowMap

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.get("")
async def list_workflows(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowList:
    reads = workflow_pages.WorkflowReads(session, account)
    folder = await reads.read_folder()
    return schemas.WorkflowList(workflows=await reads.list_rows(folder.list_workflows()))


@router.get("/map")
async def read_workflow_map(
    session: SessionDep, account: Account = Depends(current_admin_account)
) -> dict[str, schemas.WorkflowMapPart]:
    return await WorkflowMap(await ManifestFolder.check_all()).list_parts(session, account)


@router.get("/events", dependencies=[Depends(current_admin_account)])
async def list_workflow_events(session: SessionDep) -> dict[str, schemas.WorkflowEventChoice]:
    return await events.list_events(session, (await ManifestFolder.read_all()).files)


@router.get("/watchers", dependencies=[Depends(current_admin_account)])
async def list_watchers(session: SessionDep) -> list[schemas.WatcherRow]:
    folder = await ManifestFolder.check_all()
    return await workflow_pages.WatcherReads(session, folder).list_rows()


@router.post("/files/check", dependencies=[Depends(current_admin_account)])
async def check_workflow_file(
    text: str = Body(...), file: str | None = Body(None)
) -> schemas.WorkflowCheck:
    return await workflow_pages.check_file(text, file)


@router.get("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def read_workflow_file(file_name: str, duplicate: bool = False) -> schemas.ManifestText:
    """The file, or with ``duplicate`` the text for a new workflow with another name."""
    file = await ManifestFolder.get(file_name)
    return schemas.ManifestText.model_validate(file.duplicate() if duplicate else file)


@router.post("/files", status_code=201, dependencies=[Depends(current_admin_account)])
async def create_workflow_file(text: str = Body(..., embed=True)) -> dict[str, str]:
    file = await ManifestFolder.create(text)
    return {"file": file.file_name}


@router.put("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def update_workflow_file(
    file_name: str, text: str = Body(...), changed_at: datetime = Body(..., alias="changedAt")
) -> dict[str, str]:
    await ManifestFolder.update(file_name, text, changed_at)
    return {"file": file_name}


@router.delete("/files/{file_name}", status_code=204, dependencies=[Depends(current_admin_account)])
async def delete_workflow_file(file_name: str) -> None:
    await ManifestFolder.remove(file_name)


@router.get("/watchers/{name}", dependencies=[Depends(current_admin_account)])
async def read_watcher(name: str) -> schemas.ManifestText:
    """The file of a watcher that comes with a service, which an admin reads and copies."""
    file = await ManifestFolder.get_service_watcher(name)
    return schemas.ManifestText.model_validate(file)


@router.get("/{name}/runs")
async def read_workflow_runs(
    name: str,
    session: SessionDep,
    before: Annotated[str, Query(description="Only the runs before this run.")],
    account: Account = Depends(current_account),
) -> schemas.WorkflowRunPage:
    return await workflow_pages.WorkflowPage(session, account, name).read_runs(before)


# The last route, because its path also matches ``/map``, ``/events`` and ``/watchers``.
@router.get("/{name}")
async def read_workflow(
    name: str, session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowDetail:
    return await workflow_pages.WorkflowPage(session, account, name).read()
