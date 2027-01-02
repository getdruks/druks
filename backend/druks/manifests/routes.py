"""The Workflows page for each account, and the manifest files for an admin."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.forwarding import WorkerAwareRoute, served_by_worker
from druks.catalog import Catalog
from druks.catalog.files import FileSet
from druks.durable import Run

from . import events, schemas, workflow_pages
from .release_files import ReleaseFiles
from .workflow_map import WorkflowMap

router = APIRouter(prefix="/api/workflows", tags=["workflows"], route_class=WorkerAwareRoute)


@router.get("")
async def list_workflows(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowList:
    reads = workflow_pages.WorkflowReads(session, account, await Catalog.current(session))
    release = await reads.read_files()
    return schemas.WorkflowList(workflows=await reads.list_rows(release.list_workflows()))


@router.get("/map")
async def read_workflow_map(
    session: SessionDep, account: Account = Depends(current_admin_account)
) -> dict[str, schemas.WorkflowMapPart]:
    catalog = await Catalog.current(session)
    release = await ReleaseFiles.check_all(session, catalog)
    return await WorkflowMap(release, catalog).list_parts(session, account)


@router.get("/events", dependencies=[Depends(current_admin_account)])
async def list_workflow_events(session: SessionDep) -> dict[str, schemas.WorkflowEventChoice]:
    release = await ReleaseFiles.read_all(session, await Catalog.current(session))
    return await events.list_events(session, release.files)


@router.get("/watchers", dependencies=[Depends(current_admin_account)])
async def list_watchers(session: SessionDep) -> list[schemas.WatcherRow]:
    catalog = await Catalog.current(session)
    release = await ReleaseFiles.check_all(session, catalog)
    return await workflow_pages.WatcherReads(session, release, catalog).list_rows()


@router.post("/files/check", dependencies=[Depends(current_admin_account)])
@served_by_worker
async def check_workflow_file(
    session: SessionDep, text: str = Body(...), file: str | None = Body(None)
) -> schemas.WorkflowCheck:
    return await workflow_pages.check_file(session, text, file)


@router.get("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def read_workflow_file(
    session: SessionDep, file_name: str, duplicate: bool = False
) -> schemas.ManifestText:
    """The file, or with ``duplicate`` the text for a new workflow with another name."""
    file = ReleaseFiles.read_one(await FileSet.current(session), file_name)
    return schemas.ManifestText.model_validate(file.duplicate() if duplicate else file)


@router.post("/files", status_code=201)
@served_by_worker
async def create_workflow_file(
    session: SessionDep,
    text: str = Body(..., embed=True),
    account: Account = Depends(current_admin_account),
) -> schemas.SavedFile:
    before = await Catalog.current(session)
    file = await ReleaseFiles.create(text, account)
    return await _describe_save(session, file.file_name, before)


@router.put("/files/{file_name}")
@served_by_worker
async def update_workflow_file(
    session: SessionDep,
    file_name: str,
    text: str = Body(...),
    changed_at: datetime = Body(..., alias="changedAt"),
    account: Account = Depends(current_admin_account),
) -> schemas.SavedFile:
    before = await Catalog.current(session)
    await ReleaseFiles.update(file_name, text, changed_at, account)
    return await _describe_save(session, file_name, before)


@router.delete("/files/{file_name}")
@served_by_worker
async def delete_workflow_file(
    session: SessionDep, file_name: str, account: Account = Depends(current_admin_account)
) -> schemas.SavedFile:
    before = await Catalog.current(session)
    await ReleaseFiles.remove(file_name, account)
    return await _describe_save(session, file_name, before)


async def _describe_save(
    session: AsyncSession, file_name: str, before: Catalog
) -> schemas.SavedFile:
    earlier_runs = await Run.count_on_earlier_files(session, before, await Catalog.current(session))
    return schemas.SavedFile(file=file_name, earlier_runs=earlier_runs)


@router.get("/watchers/{name}", dependencies=[Depends(current_admin_account)])
async def read_watcher(session: SessionDep, name: str) -> schemas.ManifestText:
    """The file of a watcher that comes with a service, which an admin reads and copies."""
    file = await ReleaseFiles.get_service_watcher(session, name)
    return schemas.ManifestText.model_validate(file)


@router.get("/{name}/runs")
async def read_workflow_runs(
    name: str,
    session: SessionDep,
    before: Annotated[str, Query(description="Only the runs before this run.")],
    account: Account = Depends(current_account),
) -> schemas.WorkflowRunPage:
    catalog = await Catalog.current(session)
    return await workflow_pages.WorkflowPage(session, account, catalog, name).read_runs(before)


# The last route, because its path also matches ``/map``, ``/events`` and ``/watchers``.
@router.get("/{name}")
@served_by_worker
async def read_workflow(
    name: str, session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowDetail:
    catalog = await Catalog.current(session)
    return await workflow_pages.WorkflowPage(session, account, catalog, name).read()
