from druks.services.github import Github
from druks.services.github.exceptions import GitHubRebaseError
from druks.workflows import task

from .models import WorkItem
from .workflows import Build


@task(retries=3)
async def follow_blocker(work_item_id: int) -> None:
    """Move a work item's branch onto its blocker's change. While the blocker's PR is open,
    that is the tip of the PR's branch. After its merge it is the default branch, which
    becomes the base of the item's PR. A change that cannot apply stops the item's build
    and leaves its branch as it is."""
    item = await WorkItem.get(id=work_item_id)
    # An earlier task can have moved the branch onto the default branch already. A branch
    # with no PR yet moves when its PR opens, because its implementer still works on it.
    if item.base_pr_number and item.has_open_pr:
        github = await Github.get_client(item.repo)
        blocker = await github.get_pull_request(item.repo, item.base_pr_number)
        try:
            if blocker["merged"]:
                onto = (await github.get_repository(item.repo))["default_branch"]
                pull_request = await github.get_pull_request(item.repo, item.pr_number)
                # GitHub moves the PR itself when the merge deletes the blocker's branch.
                if pull_request["base"]["ref"] != onto:
                    await github.update_pull_request_base(item.repo, item.pr_number, base=onto)
                merge_commit = await github.get_merge_commit(item.repo, item.base_pr_number)
                # An implementer that sees the merge can move the branch before its PR opens.
                if not await github.has_commit(item.repo, item.branch, merge_commit):
                    await github.rebase_branch(
                        item.repo, item.branch, onto=onto, since=item.base_sha
                    )
                await item.update(base_pr_number=None, base_sha=None)
            else:
                onto = blocker["head"]["ref"]
                tip = await github.rebase_branch(
                    item.repo, item.branch, onto=onto, since=item.base_sha
                )
                await item.update(base_sha=tip)
        except GitHubRebaseError as error:
            await Build.cancel(item, failure=str(error))
        else:
            await item.announce("build.base_updated", branch=onto)
            # A build that waits for its blocker's merge reads where its branch sits again.
            await Build.answer(item, "pr.changed", action="moved")
