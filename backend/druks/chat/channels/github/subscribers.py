from druks.chat.channels.github.channel import GitHubChannel
from druks.db import db_session
from druks.services.github import Github
from druks.signals import subscribe


@subscribe("ticket.commented", source="github", author_is_bot=False, author_can_write=True)
async def route_issue_comment(*, identifier: str, **comment: object) -> None:
    await GitHubChannel.route_message(db_session(), await Github.get(), identifier, comment)


@subscribe("github.pr_commented", author_is_bot=False, author_can_write=True)
async def route_pull_request_comment(
    *, repo: str, pr_number: int, review_thread_id: int | None, **comment: object
) -> None:
    await GitHubChannel.route_message(
        db_session(),
        await Github.get(),
        f"{repo}#{pr_number}",
        comment,
        review_thread_id=review_thread_id,
    )
