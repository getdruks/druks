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
from druks.settings import get_settings

from . import events, schemas, workflow_map, workflow_pages
from .exceptions import ManifestError
from .files import ManifestFile

router = APIRouter(prefix="/api/workflows", tags=["workflows"], route_class=WorkerAwareRoute)


@router.get("")
async def list_workflows(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowList:
    files = await workflow_pages.list_files(session, account)
    return schemas.WorkflowList(workflows=await workflow_pages.list_rows(session, account, files))


@router.get("/map")
async def read_workflow_map(
    session: SessionDep, account: Account = Depends(current_admin_account)
) -> dict[str, schemas.WorkflowMapPart]:
    return await workflow_map.get_workflow_map(session, account)


@router.get("/events", dependencies=[Depends(current_admin_account)])
async def list_workflow_events(session: SessionDep) -> dict[str, schemas.WorkflowEventChoice]:
    files = await ManifestFile.read_all(session, await Catalog.current(session))
    return await events.list_events(session, files)


@router.get("/watchers", dependencies=[Depends(current_admin_account)])
async def list_watchers(session: SessionDep) -> list[schemas.WatcherRow]:
    return await workflow_pages.list_watchers(session)


@router.post("/files/check", dependencies=[Depends(current_admin_account)])
@served_by_worker
async def check_workflow_file(
    session: SessionDep, text: str = Body(...), file: str | None = Body(None)
) -> schemas.WorkflowCheck:
    release = await FileSet.current(session)
    installed = ManifestFile.get(release, file) if file else ManifestFile()
    try:
        checked = await installed.check_text(release, text)
    except ManifestError as error:
        return schemas.WorkflowCheck.model_validate(
            {
                "problems": ManifestFile(text=text).locate_problems(error),
                "manifest": None,
                "step_files": [],
            }
        )
    step_files = []
    if checked.kind == "Workflow":
        step_files = checked.list_step_files(release)
    return schemas.WorkflowCheck.model_validate(
        {
            "problems": [],
            "manifest": checked.manifest.model_dump(by_alias=True, exclude_defaults=True),
            "step_files": step_files,
            "timezone": get_settings().timezone,
            "replaced_watchers": checked.list_replaced_watchers(),
        }
    )


@router.get("/files/{file_name}", dependencies=[Depends(current_admin_account)])
async def read_workflow_file(
    session: SessionDep, file_name: str, duplicate: bool = False
) -> schemas.WorkflowFile:
    """The file, or with ``duplicate`` the text for a new workflow with another name."""
    file = ManifestFile.get(await FileSet.current(session), file_name)
    return schemas.WorkflowFile.model_validate(file.duplicate() if duplicate else file)


@router.post("/files", status_code=201)
@served_by_worker
async def create_workflow_file(
    session: SessionDep,
    text: str = Body(..., embed=True),
    account: Account = Depends(current_admin_account),
) -> schemas.SavedFile:
    before = await Catalog.current(session)
    file = await ManifestFile.create(text, account)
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
    await ManifestFile.update(file_name, text, changed_at, account)
    return await _describe_save(session, file_name, before)


@router.delete("/files/{file_name}")
@served_by_worker
async def delete_workflow_file(
    session: SessionDep, file_name: str, account: Account = Depends(current_admin_account)
) -> schemas.SavedFile:
    before = await Catalog.current(session)
    await ManifestFile.remove(file_name, account)
    return await _describe_save(session, file_name, before)


async def _describe_save(
    session: AsyncSession, file_name: str, before: Catalog
) -> schemas.SavedFile:
    earlier_runs = await Run.count_on_earlier_files(session, before, await Catalog.current(session))
    return schemas.SavedFile(file=file_name, earlier_runs=earlier_runs)


@router.get("/watchers/{name}", dependencies=[Depends(current_admin_account)])
async def read_watcher(session: SessionDep, name: str) -> schemas.WorkflowFile:
    """The file of a watcher that comes with a service, which an admin reads and copies."""
    file = await ManifestFile.get_service_watcher(session, name)
    return schemas.WorkflowFile.model_validate(file)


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
@served_by_worker
async def read_workflow(
    name: str, session: SessionDep, account: Account = Depends(current_account)
) -> schemas.WorkflowDetail:
    return await workflow_pages.get_workflow(session, account, name)
