from datetime import UTC, datetime
from urllib.parse import quote

from druks.files import File
from druks.services.meta import MetaAccountsClient, MetaClient, MetaError
from druks.services.meta.constants import GRAPH_VERSION


class FacebookPagesClient(MetaAccountsClient):
    """The Facebook Pages of the installation, each with its own access token. The account
    of a call is the ID of the Page."""

    name = "Facebook Pages"
    calls = ("send_private_reply", "reply_to_comment", "publish_post", "list_due_results")
    picture_types = ("image/jpeg", "image/png", "image/bmp", "image/gif", "image/tiff")
    uncovered_account_fix = "Install Facebook Pages again as a person who manages the Page."
    network = "facebook"
    posts_edge = "published_posts"
    published_field = "created_time"

    async def reply_to_comment(self, account: str, comment_id: str, text: str) -> dict:
        """Answer the comment ``comment_id`` on a post of the Page ``account`` with the
        comment ``text``. Give the ID of the reply as ``message_id``."""
        reply = await self.request(
            "POST",
            f"/{quote(comment_id, safe='')}/comments",
            headers=self.get_headers(account),
            json={"message": text},
        )
        await self.remember_sent(reply["id"])
        return {"message_id": reply["id"]}

    async def publish_post(
        self, account: str, text: str, file: File | None = None, cover: File | None = None
    ) -> dict:
        """Publish a post on the Page. Give ``live_post``, the key that each comment on the
        post carries, the ``url`` of the post, and the time ``published_at``."""
        headers = self.get_headers(account)
        self._check_post_media(file, cover)
        if not file:
            sent = await self.request(
                "POST", f"/{account}/feed", headers=headers, json={"message": text}
            )
            post_id = sent["id"]
        elif file.content_type in self.picture_types:
            photo = await self.request(
                "POST",
                f"/{account}/photos",
                headers=headers,
                json={"url": file.get_public_url(), "caption": text},
            )
            post_id = photo["post_id"]
        else:
            # Meta takes a video at its video host, and the cover only as bytes.
            videos = MetaClient(self.access_tokens[account])
            videos.url = f"https://graph-video.facebook.com/{GRAPH_VERSION}"
            video = await videos.request(
                "POST",
                f"/{account}/videos",
                data={"description": text, "file_url": file.get_public_url()},
                files={"thumb": (cover.name, await cover.read_bytes(), cover.content_type)}
                if cover
                else None,
            )
            # Meta answers with the ID of the video. A comment carries the ID of its post.
            async for posts in self._poll_publication(
                account, f"/{account}/published_posts", fields="id,attachments{target}", limit=100
            ):
                post_id = next(
                    (
                        post["id"]
                        for post in posts["data"]
                        for attachment in post.get("attachments", {}).get("data", [])
                        if attachment.get("target", {}).get("id") == video["id"]
                    ),
                    None,
                )
                if post_id:
                    break
            else:
                raise MetaError(
                    f"Facebook has no post for video {video['id']}. "
                    "Check the Page before you try again."
                )
        post = await self.request(
            "GET", f"/{post_id}", headers=headers, params={"fields": "permalink_url,created_time"}
        )
        return {
            "live_post": f"facebook:{post_id.rpartition('_')[2]}",
            "url": post["permalink_url"],
            "published_at": datetime.fromisoformat(post["created_time"]).astimezone(UTC),
        }

    async def _get_figures(self, account: str, post_id: str) -> dict:
        post = await self.request(
            "GET",
            f"/{quote(post_id, safe='')}",
            headers=self.get_headers(account),
            params={
                "fields": "insights.metric(post_media_view),"
                "reactions.type(LIKE).limit(0).summary(total_count),"
                "comments.filter(stream).limit(0).summary(total_count),shares"
            },
        )
        insights = self._get_insight_totals(post.get("insights", {"data": []}))
        return {
            "views": insights.get("post_media_view"),
            "likes": post.get("reactions", {}).get("summary", {}).get("total_count"),
            "comments": post.get("comments", {}).get("summary", {}).get("total_count"),
            "shares": post.get("shares", {}).get("count"),
        }
