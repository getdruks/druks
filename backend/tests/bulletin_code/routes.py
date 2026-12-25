from typing import Annotated

from druks.db import db_session
from fastapi import APIRouter, Body, HTTPException, status
from sqlalchemy import insert, select

from bulletin_code.manifest import Post
from bulletin_code.workflows import Deliver

router = APIRouter(prefix="/posts")


@router.post("/import", status_code=status.HTTP_201_CREATED, operation_id="import_posts")
async def import_posts(
    titles: Annotated[list[str], Body()], address: Annotated[str, Body()]
) -> dict[str, str]:
    """Add a post for each title and deliver it. All of them are added, or none."""
    session = db_session()
    table = Post.__table__
    runs = {}
    for title in titles:
        if await session.scalar(select(table.c.id).where(table.c.title == title)):
            raise HTTPException(status.HTTP_409_CONFLICT, f"The post {title} exists.")
        post_id = await session.scalar(
            insert(table)
            .values(title=title, text=f"# {title}", address=address)
            .returning(table.c.id)
        )
        runs[title] = await Deliver.start(subject=await session.get(Post, post_id))
    return runs
