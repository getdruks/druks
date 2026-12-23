import json

import httpx

from druks.services.client import ServiceClient

from .exceptions import TiktokError


class TiktokClient(ServiceClient):
    """The requests of the TikTok API for Business, as the TikTok account that installed the
    app. Each call names the account by its ``business_id``, the ID that TikTok gives the
    app for the account."""

    name = "TikTok"
    error = TiktokError
    calls = ("send_private_reply", "reply_to_comment")

    def __init__(self, access_token: str) -> None:
        self.url = "https://business-api.tiktok.com/open_api/v1.3"
        self.headers = {"Access-Token": access_token}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["message"]

    async def request(self, method: str, path: str, **values) -> dict:
        """The ``data`` of TikTok's answer. TikTok refuses most requests with HTTP 200 and a
        ``code`` other than 0."""
        answer = await super().request(method, path, **values)
        if answer["code"]:
            raise TiktokError(
                f"TikTok answered {method} {self.url}{path} with code {answer['code']}: "
                f"{answer['message']}"
            )
        return answer["data"]

    async def get_comment(self, account: str, post_id: str, comment_id: str) -> dict | None:
        """The comment ``comment_id`` on the post ``post_id``, with ``owner``, true when the
        account wrote it. None when the post has no such comment."""
        page = await self.request(
            "GET",
            "/business/comment/list/",
            params={
                "business_id": account,
                "video_id": post_id,
                "comment_ids": json.dumps([comment_id]),
            },
        )
        return next(
            (comment for comment in page["comments"] if comment["comment_id"] == comment_id), None
        )

    async def send_private_reply(self, account: str, comment_id: str, text: str) -> dict:
        """Answer the high-intent comment ``comment_id`` with a direct message of ``text`` to
        its author. Give the ID of the message as ``reply_id``. TikTok decides which
        comments take a private reply."""
        sent = await self.request(
            "POST",
            "/business/message/send/",
            json={
                "business_id": account,
                "direct_reply": {
                    "reply_type": "COMMENT_REPLY",
                    "comment_reply": {"comment_id": comment_id},
                },
                "message_type": "TEXT",
                "text": {"body": text},
            },
        )
        return {"reply_id": sent["message"]["message_id"]}

    async def reply_to_comment(
        self, account: str, post_id: str, comment_id: str, text: str
    ) -> dict:
        """Answer the comment ``comment_id`` on the post ``post_id`` in public, with
        ``text``. Give the ID of the reply as ``reply_id``. TikTok names a comment only
        with its post."""
        reply = await self.request(
            "POST",
            "/business/comment/reply/create/",
            json={
                "business_id": account,
                "video_id": post_id,
                "comment_id": comment_id,
                "text": text,
            },
        )
        await self.remember_sent(reply["comment_id"])
        return {"reply_id": reply["comment_id"]}
