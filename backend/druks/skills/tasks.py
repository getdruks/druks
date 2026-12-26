from druks.accounts.models import Account
from druks.db import db_session
from druks.notifications.outbox import notify_account
from druks.redis import get_client
from druks.settings import get_settings
from druks.skills import constants as skills
from druks.skills.install import FETCH_ERRORS
from druks.skills.models import SkillCollection
from druks.workflows import task


@task
async def sync_skill_collection(collection_id: str) -> None:
    """Sync the collection after a push to its repository. A refused sync keeps the skills,
    and the admins hear of it."""
    session = db_session()
    try:
        await SkillCollection.sync(session, collection_id, get_settings().skills_dir)
    except FETCH_ERRORS as error:
        notification_key = f"{skills.SYNC_FAILED_NOTIFICATION_KEY_PREFIX}{collection_id}"
        if await get_client().set(
            notification_key, 1, nx=True, ex=skills.SYNC_FAILED_NOTIFICATION_SECONDS
        ):
            collection = await session.get(SkillCollection, collection_id)
            for admin in await Account.list_admins(session):
                await notify_account(
                    session,
                    admin.id,
                    collection_id=collection_id,
                    reason=skills.SYNC_FAILED_REASON,
                    body=skills.SYNC_FAILED_NOTIFICATION.format(repo=collection.name, reason=error),
                    path="/settings/skills",
                )
