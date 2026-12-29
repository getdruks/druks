from asyncio import sleep
from collections.abc import AsyncIterator
from typing import ClassVar
from urllib.parse import quote

import httpx

from druks.files import File
from druks.services.client import ServiceClient

from .constants import GRAPH_VERSION
from .exceptions import MetaError


class MetaClient(ServiceClient):
    """The Graph API of Meta, with one access token. Each Meta service calls the same API, and
    Meta refuses each request with the same error body, so the client of each Meta service
    makes its calls here."""

    name = "Meta"
    error = MetaError
    url = f"https://graph.facebook.com/{GRAPH_VERSION}"

    def __init__(self, access_token: str) -> None:
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        # Meta's message holds the code and the title of the error, its details the cause.
        message = error["message"]
        if details := error.get("error_data", {}).get("details"):
            message = f"{message}: {details}"
        return message

    async def list_pages(self, fields: tuple[str, ...]) -> list[dict]:
        """Each Page that the person of the access token granted to the Meta app, with its
        ``access_token``, the ``tasks`` of the person on it, and each other field of
        ``fields``."""
        pages = []
        params = {"fields": ",".join(("id", "tasks", "access_token", *fields))}
        while True:
            answer = await self.request("GET", "/me/accounts", params=params)
            pages += answer["data"]
            if "next" not in answer.get("paging", {}):
                return pages
            params = {**params, "after": answer["paging"]["cursors"]["after"]}

    async def subscribe(self, page_id: str, fields: tuple[str, ...]) -> None:
        """Subscribe the Meta app to the fields ``fields`` of the Page ``page_id``, whose access
        token the client has. Without the subscription, Meta sends no event of the Page, and
        none of the Instagram account that is linked to it."""
        await self.request(
            "POST", f"/{page_id}/subscribed_apps", params={"subscribed_fields": ",".join(fields)}
        )


class MetaAccountsClient(MetaClient):
    """``access_tokens`` holds the token of the Facebook Page of each account. Meta takes a
    request of an account only with that token."""

    uncovered_account_fix: ClassVar[str]
    picture_types: ClassVar[tuple[str, ...]]

    def __init__(self, access_tokens: dict[str, str]) -> None:
        self.access_tokens = access_tokens
        self.headers = {}

    async def get_comment(self, account: str, comment_id: str, *, fields: str) -> dict:
        """Read the comment ``comment_id`` on a post of the account ``account``.
        ``fields`` names the fields to read, separated by commas."""
        return await self.request(
            "GET",
            f"/{quote(comment_id, safe='')}",
            headers=self.get_headers(account),
            params={"fields": fields},
        )

    async def send_private_reply(self, account: str, comment_id: str, text: str) -> dict:
        """Send ``text`` in a message to the person who wrote the comment ``comment_id`` on a
        post of the account ``account``: Meta's private reply. Give the ID of the message as
        ``message_id``."""
        sent = await self.request(
            "POST",
            f"/{account}/messages",
            headers=self.get_headers(account),
            json={"recipient": {"comment_id": comment_id}, "message": {"text": text}},
        )
        await self.remember_sent(sent["message_id"])
        return {"message_id": sent["message_id"]}

    def get_headers(self, account: str) -> dict[str, str]:
        """The headers of a request of the account ``account``, with the access token of its
        Page."""
        if account not in self.access_tokens:
            raise MetaError(
                f"{self.name} covers no account {account}. {self.uncovered_account_fix}"
            )
        return {"Authorization": f"Bearer {self.access_tokens[account]}"}

    def _check_post_media(self, file: File | None, cover: File | None) -> None:
        """Refuse a file or a cover that the network does not take, before a request."""
        pictures = ", ".join(self.picture_types)
        videos = ("video/mp4", "video/quicktime")
        if file and file.content_type not in (*self.picture_types, *videos):
            raise MetaError(
                f"The file has type '{file.content_type}'. Give {self.name} a picture "
                f"({pictures}) or a video (MP4 or MOV)."
            )
        if cover and (not file or file.content_type not in videos):
            raise MetaError("Only a video takes a cover. Give a video or omit the cover.")
        if cover and cover.content_type not in self.picture_types:
            raise MetaError(
                f"The cover has type '{cover.content_type}'. Give {self.name} a picture "
                f"({pictures})."
            )

    async def _poll_publication(self, account: str, path: str, **params) -> AsyncIterator[dict]:
        """Read ``path`` of the account now, and then once a minute for five minutes. Meta
        asks for that pace while it prepares a post."""
        for attempt in range(6):
            if attempt:
                await sleep(60)
            yield await self.request("GET", path, headers=self.get_headers(account), params=params)
