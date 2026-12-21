from dbos import DebouncerClient, EnqueueOptions

from druks.db import db_session
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import get_dbos_client
from druks.registry import service_registry
from druks.signals import subscribe
from druks.skills.constants import SYNC_DELAY_LIMIT_SECONDS, SYNC_DELAY_SECONDS
from druks.skills.models import SkillCollection
from druks.skills.tasks import sync_skill_collection


@subscribe("github.repo_pushed", to_default_branch=True)
async def github_push_syncs_its_skills(*, repo: str, **_: object) -> None:
    await _queue_skill_sync("github.com", repo)


@subscribe("gitlab.repo_pushed", to_default_branch=True)
async def gitlab_push_syncs_its_skills(*, project_path: str, **_: object) -> None:
    await _queue_skill_sync("gitlab.com", project_path)


@subscribe("forgejo.repo_pushed", to_default_branch=True)
async def forgejo_push_syncs_its_skills(*, repo: str, **_: object) -> None:
    # Found by its slug: an import would load Forgejo in an installation that left it out.
    await _queue_skill_sync(await service_registry.get("forgejo").get_host(), repo)


async def _queue_skill_sync(host: str, repo: str) -> None:
    # A task, not a sync here: a subscriber that raises fails the webhook, and the subscribers
    # after it do not run. DBOS joins the pushes that come while the sync waits into that
    # sync, which reads the branch when it starts. The wait is outside the transaction of the
    # webhook, so a webhook that fails later still leaves its sync.
    collection = await SkillCollection.get_for_repo(db_session(), host, repo)
    if collection:
        options: EnqueueOptions = {
            "workflow_name": sync_skill_collection.name,
            "queue_name": TASK_QUEUE,
        }
        syncs = DebouncerClient(
            get_dbos_client(), options, debounce_timeout_sec=SYNC_DELAY_LIMIT_SECONDS
        )
        await syncs.debounce_async(
            collection.id, SYNC_DELAY_SECONDS, {"collection_id": collection.id}
        )
