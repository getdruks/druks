from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_admin_account
from druks.api.dependencies import SessionDep, SettingsDep
from druks.api.forwarding import WorkerAwareRoute, served_by_worker
from druks.files.constants import MAX_UPLOAD_BYTES
from druks.locks import lock

from . import install
from .constants import COLLECTION_LOCK_PREFIX
from .models import UPLOAD_SOURCE_PREFIX, Skill, SkillCollection
from .schemas import CollectionResponse, SkillResponse

router = APIRouter(route_class=WorkerAwareRoute)


@router.get("", response_model=list[CollectionResponse])
async def list_collections(session: SessionDep) -> list[SkillCollection]:
    return await SkillCollection.list_all(session)


@router.post("", response_model=CollectionResponse, dependencies=[Depends(current_admin_account)])
@served_by_worker
async def install_collection(
    session: SessionDep,
    settings: SettingsDep,
    url: str = Body(..., embed=True),
) -> SkillCollection:
    if await SkillCollection.get_for_source(session, url):
        raise HTTPException(
            status_code=409, detail=f"Collection {url!r} already installed; remove it first."
        )
    with _install_errors(settings.skills_dir):
        contents = await install.fetch_collection(
            url, settings.skills_dir, await Skill.installed_names(session)
        )
    return await SkillCollection.create(
        session, source=url, name=contents.name, skills=contents.skills
    )


@router.post(
    "/upload", response_model=CollectionResponse, dependencies=[Depends(current_admin_account)]
)
async def upload_collection(
    session: SessionDep, settings: SettingsDep, files: list[UploadFile]
) -> SkillCollection:
    folder_files = await _read_folder(files)
    with _install_errors(settings.skills_dir):
        folder = install.get_top_folder(folder_files)
        source = f"{UPLOAD_SOURCE_PREFIX}{folder}"
        if await SkillCollection.get_for_source(session, source):
            raise HTTPException(
                status_code=409,
                detail=f"A folder named {folder} is already uploaded. Remove it first, "
                "or press Upload again on its card.",
            )
        skills = install.install_files(
            folder_files, settings.skills_dir, await Skill.installed_names(session)
        )
    return await SkillCollection.create(session, source=source, name=folder, skills=skills)


@router.post(
    "/{collection_id}/sync",
    response_model=CollectionResponse,
    dependencies=[Depends(current_admin_account)],
)
@served_by_worker
async def sync_collection(
    session: SessionDep, collection_id: str, settings: SettingsDep
) -> SkillCollection:
    collection = await _get_collection(session, collection_id)
    if collection.is_upload:
        raise HTTPException(
            status_code=422, detail="This collection comes from a folder. Press Upload again."
        )
    with _install_errors(settings.skills_dir):
        synced = await SkillCollection.sync(session, collection_id, settings.skills_dir)
    if not synced:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id!r} not found")
    return synced


@router.post(
    "/{collection_id}/upload",
    response_model=CollectionResponse,
    dependencies=[Depends(current_admin_account)],
)
async def upload_collection_again(
    session: SessionDep, collection_id: str, settings: SettingsDep, files: list[UploadFile]
) -> SkillCollection:
    collection = await _get_collection(session, collection_id)
    if not collection.is_upload:
        raise HTTPException(
            status_code=422, detail="This collection comes from a repository. Press Sync now."
        )
    folder_files = await _read_folder(files)
    with _install_errors(settings.skills_dir):
        skills = install.install_files(
            folder_files,
            settings.skills_dir,
            await Skill.installed_names(session) - {skill.name for skill in collection.skills},
        )
    await collection.replace_skills(skills)
    return collection


@router.patch(
    "/{collection_id}/skills/{name}",
    response_model=SkillResponse,
    dependencies=[Depends(current_admin_account)],
)
async def set_skill_enabled(
    session: SessionDep,
    collection_id: str,
    name: str,
    enabled: bool = Body(..., embed=True),
) -> Skill:
    skill = await Skill.get(session, name)
    if not skill or skill.collection_id != collection_id:
        raise HTTPException(status_code=404, detail=f"Skill {name!r} not found")
    skill.enabled = enabled
    await session.flush()
    return skill


@router.delete("/{collection_id}", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_collection(session: SessionDep, collection_id: str) -> None:
    # Under the lock of a sync, so that a sync that waits does not write the files back.
    async with lock(f"{COLLECTION_LOCK_PREFIX}{collection_id}"):
        collection = await session.get(SkillCollection, collection_id)
        if not collection:
            raise HTTPException(status_code=404, detail=f"Collection {collection_id!r} not found")
        for skill in collection.skills:
            install.remove_files(skill.path)
        await collection.delete()
        await session.commit()


async def _get_collection(session: AsyncSession, collection_id: str) -> SkillCollection:
    collection = await session.get(SkillCollection, collection_id)
    if not collection:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id!r} not found")
    return collection


async def _read_folder(files: list[UploadFile]) -> dict[str, bytes]:
    # Starlette keeps each part in a temporary file, so the sum is known before a read.
    if sum(file.size or 0 for file in files) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"That folder is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. "
            "Upload only the skill folders.",
        )
    return {file.filename or "": await file.read() for file in files}


@contextmanager
def _install_errors(skills_dir: Path) -> Iterator[None]:
    try:
        yield
    except install.FETCH_ERRORS as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except OSError as error:
        # A write failure (missing/unwritable skills_dir, disk full) is a server
        # condition, not the client's — surface it legibly instead of an opaque 500.
        raise HTTPException(
            status_code=500, detail=f"Could not write skills under {skills_dir}: {error}"
        ) from error
