import logging
from asyncio import sleep
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import quote

import httpx

from druks.exceptions import DruksError
from druks.files import File
from druks.services.client import ServiceClient, SocialMediaClient

from .constants import GRAPH_VERSION, VIDEO_TYPES
from .exceptions import MetaError, MetaInvalidParameterError

logger = logging.getLogger(__name__)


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


class MetaAccountsClient(MetaClient, SocialMediaClient):
    """``access_tokens`` holds the token of the Facebook Page of each account. Meta takes a
    request of an account only with that token."""

    uncovered_account_fix: ClassVar[str]
    picture_types: ClassVar[tuple[str, ...]]
    network: ClassVar[str]
    posts_edge: ClassVar[str]
    published_at_field: ClassVar[str]
    url_field: ClassVar[str]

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

    def get_error(self, response: httpx.Response, message: str) -> DruksError:
        # A proxy in front of Meta answers some failures with no JSON.
        try:
            code = response.json()["error"]["code"]
        except (ValueError, KeyError):
            code = None
        if code == 100:
            return MetaInvalidParameterError(message)
        return super().get_error(response, message)

    @classmethod
    def get_live_post_key(cls, post_id: str) -> str:
        """The key that each comment on the post ``post_id`` carries. Facebook gives a post
        of a Page the ID <page ID>_<post ID>."""
        return f"{cls.network}:{post_id.rpartition('_')[2]}"

    @classmethod
    def check_arguments(cls, call: str, arguments: dict) -> None:
        if call == "publish_post":
            cls.check_post_media(arguments.get("file"), arguments.get("cover"))

    @classmethod
    def check_post_media(cls, file: File | None, cover: File | None) -> None:
        """Refuse a file or a cover that the network does not take, before a request."""
        pictures = ", ".join(cls.picture_types)
        if file and file.content_type not in (*cls.picture_types, *VIDEO_TYPES):
            raise MetaError(
                f"The file has type '{file.content_type}'. Give {cls.name} a picture "
                f"({pictures}) or a video (MP4 or MOV)."
            )
        if cover and (not file or file.content_type not in VIDEO_TYPES):
            raise MetaError("Only a video takes a cover. Give a video or omit the cover.")
        if cover and cover.content_type not in cls.picture_types:
            raise MetaError(
                f"The cover has type '{cover.content_type}'. Give {cls.name} a picture "
                f"({pictures})."
            )

    async def stream_answers(self, account: str, path: str, **params) -> AsyncIterator[dict]:
        """The answer of ``path`` of the account now, and then once a minute for five minutes.
        Meta asks for that pace while it prepares a post."""
        for attempt in range(6):
            if attempt:
                await sleep(60)
            yield await self.request("GET", path, headers=self.get_headers(account), params=params)

    async def list_published_posts(self, since: datetime, until: datetime) -> list[dict]:
        """The posts that Meta published on each account from ``since`` to ``until``. Meta
        takes whole seconds, so a post up to a second outside is in the answer too."""
        posts = []
        for account in self.access_tokens:
            params = {
                "fields": f"id,{self.published_at_field}",
                "since": int(since.timestamp()) - 1,
                "until": int(until.timestamp()) + 1,
            }
            while True:
                answer = await self.request(
                    "GET",
                    f"/{account}/{self.posts_edge}",
                    headers=self.get_headers(account),
                    params=params,
                )
                posts += [
                    {
                        **post,
                        "account": account,
                        "live_post": self.get_live_post_key(post["id"]),
                        "published_at": datetime.fromisoformat(post[self.published_at_field]),
                    }
                    for post in answer["data"]
                ]
                if "next" not in answer.get("paging", {}):
                    break
                # The link of the next page holds a token. The header has the token.
                params = dict(httpx.URL(answer["paging"]["next"]).params)
                params.pop("access_token", None)
        return posts

    async def get_published_post(self, account: str, post_id: str) -> dict:
        """What ``publish_post`` answers for the live post ``post_id``: ``live_post``, the
        key that each comment on the post carries, its ``url``, and the time
        ``published_at``."""
        try:
            post = await self.request(
                "GET",
                f"/{post_id}",
                headers=self.get_headers(account),
                params={"fields": f"{self.url_field},{self.published_at_field}"},
            )
        except (MetaError, httpx.HTTPError) as error:
            # The post is live, so a second call would publish it again. The message of a
            # transport error can quote a header, and so the credential.
            raise MetaError(
                f"{self.name} published the post {post_id}, but Druks could not read its "
                "address. Check the post before you try again."
            ) from error
        return {
            "live_post": self.get_live_post_key(post_id),
            "url": post[self.url_field],
            "published_at": datetime.fromisoformat(post[self.published_at_field]).astimezone(UTC),
        }

    async def get_figures(self, post: dict) -> dict:
        try:
            figures = await self.get_post_figures(post["account"], post["id"])
        except MetaInvalidParameterError as error:
            # One post without figures must not stop the results of the other posts.
            logger.warning("Meta gave no figures of post %s: %s", post["id"], error)
            figures = {}
        return {figure: figures.get(figure) for figure in ("views", "likes", "comments", "shares")}

    async def get_post_figures(self, account: str, post_id: str) -> dict:
        """The ``views``, ``likes``, ``comments`` and ``shares`` that Meta has of a post."""
        raise NotImplementedError

    @staticmethod
    def get_insight_totals(insights: dict) -> dict:
        return {
            metric["name"]: metric["values"][0]["value"]
            for metric in insights["data"]
            if metric["values"]
        }
