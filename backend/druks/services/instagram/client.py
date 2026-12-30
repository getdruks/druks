from typing import Annotated
from urllib.parse import quote

from druks.files import File
from druks.services.meta import MetaAccountsClient, MetaError
from druks.services.meta.constants import VIDEO_TYPES


class InstagramClient(MetaAccountsClient):
    """The Instagram professional accounts of the installation, each with the access token of
    the Facebook Page that the account is linked to."""

    name = "Instagram"
    calls = ("send_private_reply", "reply_to_comment", "publish_post", "list_due_results")
    picture_types = ("image/jpeg",)
    uncovered_account_fix = (
        "Link the account to a Facebook Page that you manage, and install Instagram again."
    )
    network = "instagram"
    posts_edge = "media"
    published_at_field = "timestamp"
    url_field = "permalink"

    async def reply_to_comment(self, account: str, comment_id: str, text: str) -> dict:
        """Answer the comment ``comment_id`` on a post of the account ``account`` with the
        comment ``text``. Give the ID of the reply as ``message_id``."""
        reply = await self.request(
            "POST",
            f"/{quote(comment_id, safe='')}/replies",
            headers=self.get_headers(account),
            json={"message": text},
        )
        await self.remember_sent(reply["id"])
        return {"message_id": reply["id"]}

    async def publish_post(
        self,
        account: str,
        text: str,
        file: Annotated[File, *picture_types, *VIDEO_TYPES],
        cover: Annotated[File | None, *picture_types] = None,
    ) -> dict:
        """Publish a picture, or a video as a reel, on the account. Give ``live_post``, the
        key that each comment on the post carries, the ``url`` of the post, and the time
        ``published_at``. A call that runs again publishes another post."""
        headers = self.get_headers(account)
        self.check_post_media(file, cover)
        body: dict = {"caption": text}
        if file.content_type in self.picture_types:
            body["image_url"] = file.get_signed_url()
        else:
            body.update(media_type="REELS", video_url=file.get_signed_url(), share_to_feed=True)
            if cover:
                body["cover_url"] = cover.get_signed_url()
        container = await self.request("POST", f"/{account}/media", headers=headers, json=body)
        async for container_status in self.stream_answers(
            account, f"/{container['id']}", fields="status_code,status"
        ):
            status = container_status["status_code"]
            if status == "FINISHED":
                break
            if status != "IN_PROGRESS":
                # ``status`` holds the cause, when Instagram gives one.
                cause = container_status.get("status") or status
                raise MetaError(
                    f"Instagram reports {cause} for container {container['id']}. "
                    "Check the file and its public address."
                )
        else:
            raise MetaError(
                f"Instagram still reports IN_PROGRESS for container {container['id']}, so "
                "nothing is published. Try again later."
            )
        media = await self.request(
            "POST",
            f"/{account}/media_publish",
            headers=headers,
            json={"creation_id": container["id"]},
        )
        return await self.get_published_post(account, media["id"])

    async def get_post_figures(self, account: str, post_id: str) -> dict:
        insights = await self.request(
            "GET",
            f"/{quote(post_id, safe='')}/insights",
            headers=self.get_headers(account),
            params={"metric": "views,likes,comments,shares"},
        )
        return self.get_insight_totals(insights)
