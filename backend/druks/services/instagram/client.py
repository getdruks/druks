from datetime import UTC, datetime
from urllib.parse import quote

from druks.files import File
from druks.services.meta import MetaAccountsClient, MetaError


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
    published_field = "timestamp"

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
        self, account: str, text: str, file: File | None = None, cover: File | None = None
    ) -> dict:
        """Publish a picture, or a video as a reel, on the account. Give ``live_post``, the
        key that each comment on the post carries, the ``url`` of the post, and the time
        ``published_at``."""
        headers = self.get_headers(account)
        if not file:
            raise MetaError("Instagram needs a file. Give a JPEG picture or an MP4 or MOV video.")
        self._check_post_media(file, cover)
        body: dict = {"caption": text}
        if file.content_type in self.picture_types:
            body["image_url"] = file.get_public_url()
        else:
            body.update(media_type="REELS", video_url=file.get_public_url(), share_to_feed=True)
            if cover:
                body["cover_url"] = cover.get_public_url()
        container = await self.request("POST", f"/{account}/media", headers=headers, json=body)
        async for check in self._poll_publication(
            account, f"/{container['id']}", fields="status_code"
        ):
            status = check["status_code"]
            if status == "FINISHED":
                break
            if status != "IN_PROGRESS":
                raise MetaError(
                    f"Instagram reports {status} for container {container['id']}. "
                    "Check the file and its public address."
                )
        else:
            raise MetaError(
                f"Instagram still reports IN_PROGRESS for container {container['id']}. "
                "Check the post in Instagram before you try again."
            )
        media = await self.request(
            "POST",
            f"/{account}/media_publish",
            headers=headers,
            json={"creation_id": container["id"]},
        )
        post = await self.request(
            "GET", f"/{media['id']}", headers=headers, params={"fields": "permalink,timestamp"}
        )
        return {
            "live_post": f"instagram:{media['id']}",
            "url": post["permalink"],
            "published_at": datetime.fromisoformat(post["timestamp"]).astimezone(UTC),
        }

    async def _get_figures(self, account: str, post_id: str) -> dict:
        insights = await self.request(
            "GET",
            f"/{quote(post_id, safe='')}/insights",
            headers=self.get_headers(account),
            params={"metric": "views,likes,comments,shares"},
        )
        return self._get_insight_totals(insights)
