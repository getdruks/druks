from datetime import UTC, datetime

import httpx
from druks.db import db_session
from druks.workflows import Workflow, step
from sqlalchemy import select, update

from bulletin_code.manifest import Post


class Deliver(Workflow):
    """Sends the text of a post to the address of the post, with one key for each run."""

    subject = Post

    async def run_multistep(self) -> None:
        await self.send()

    @step(retries=1)
    async def send(self) -> None:
        post = await self.subject
        # A row of an App file is read and written by name through its table.
        table = Post.__table__
        row = (
            await db_session().execute(
                select(table.c.text, table.c.address).where(table.c.id == post.id)
            )
        ).one()
        # The id of the run is the same on each attempt of the step, so a receiver that
        # got the first request answers the second from it.
        key = f"{self.workflow_id}:deliver"
        async with httpx.AsyncClient() as client:
            response = await client.post(
                row.address, json={"text": row.text}, headers={"Idempotency-Key": key}
            )
        response.raise_for_status()
        await db_session().execute(
            update(table).where(table.c.id == post.id).values(delivered_at=datetime.now(UTC))
        )
