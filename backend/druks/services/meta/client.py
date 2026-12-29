import logging
from asyncio import sleep
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from operator import itemgetter
from typing import ClassVar
from urllib.parse import quote

import httpx

from druks.files import File
from druks.services.client import ServiceClient

from .constants import GRAPH_VERSION
from .exceptions import MetaError, MetaInvalidParameterError

logger = logging.getLogger(__name__)

RESULTS_PER_POLL = 10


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

    def get_error(self, response: httpx.Response, message: str) -> MetaError:
        # A proxy in front of Meta answers some failures with no JSON.
        try:
            code = response.json()["error"]["code"]
        except (ValueError, KeyError):
            return MetaError(message)
        if code == 100:
            return MetaInvalidParameterError(message)
        return MetaError(message)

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
    network: ClassVar[str]
    posts_edge: ClassVar[str]
    published_field: ClassVar[str]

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

    async def list_due_results(
        self, position: dict | None, *, hours: Sequence[float] = (48, 168)
    ) -> tuple[dict, list[dict]]:
        """The results of the posts of each account that reached an age in ``hours`` after
        ``position``, and the position after them. An age counts from the time when Meta
        published the post. A post that reached more than one age gives one result, for the
        newest age, because Meta has only the figures of now. A poll reads the figures of at
        most ``RESULTS_PER_POLL`` posts, the posts that became due first, and the rest come
        with the next position. Without a position, the position of now and no result, so a
        post gives no result for an age that it reached before. A figure that Meta does not
        give is ``None``.

        The position holds ``since``: each age that a post reached before it is done. It is
        the time of the poll when no post waits, and else the time when the first waiting
        post became due. It also holds ``done``, the newest age done of each post that the
        search of the poll found, so that no poll gives an age twice."""
        now = datetime.now(UTC)
        if not position:
            return {"since": now.isoformat(), "done": {}}, []
        ages = sorted(hours)
        since = datetime.fromisoformat(position["since"])
        posts = [
            {**post, "account": account}
            for account in self.access_tokens
            for post in await self.list_posts(
                account,
                since=since - timedelta(hours=ages[-1]),
                until=now - timedelta(hours=ages[0]),
            )
        ]
        due = []
        for post in posts:
            published = datetime.fromisoformat(post[self.published_field])
            reached = [
                age
                for age in ages
                if age > position["done"].get(post["id"], 0)
                and since <= published + timedelta(hours=age) <= now
            ]
            if reached:
                due_at = published + timedelta(hours=reached[0])
                due.append({**post, "hours": reached[-1], "due_at": due_at})
        due.sort(key=itemgetter("due_at"))
        sent, waiting = due[:RESULTS_PER_POLL], due[RESULTS_PER_POLL:]
        results = []
        for post in sent:
            try:
                figures = await self._get_figures(post["account"], post["id"])
            except MetaInvalidParameterError as error:
                # One post without figures must not stop the results of the other posts.
                logger.warning("Meta gave no figures of post %s: %s", post["id"], error)
                figures = {}
            results.append(
                {
                    "live_post": f"{self.network}:{post['id'].rpartition('_')[2]}",
                    "hours": post["hours"],
                    "observed_at": datetime.now(UTC),
                    **{
                        figure: figures.get(figure)
                        for figure in ("views", "likes", "comments", "shares")
                    },
                }
            )
        done = {**position["done"], **{post["id"]: post["hours"] for post in sent}}
        found = {post["id"] for post in posts}
        position = {
            "since": (waiting[0]["due_at"] if waiting else now).isoformat(),
            "done": {post_id: age for post_id, age in done.items() if post_id in found},
        }
        return position, results

    async def list_posts(self, account: str, *, since: datetime, until: datetime) -> list[dict]:
        """The ID and the time of each post that Meta published on the account from ``since``
        to ``until``. Meta takes whole seconds, so a post up to a second outside is in the
        answer too."""
        posts = []
        params = {
            "fields": f"id,{self.published_field}",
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
            posts += answer["data"]
            if "next" not in answer.get("paging", {}):
                return posts
            # The link of the next page holds a token. The header has the token.
            params = dict(httpx.URL(answer["paging"]["next"]).params)
            params.pop("access_token", None)

    async def _get_figures(self, account: str, post_id: str) -> dict:
        """The ``views``, ``likes``, ``comments`` and ``shares`` that Meta has of a post."""
        raise NotImplementedError

    @staticmethod
    def _get_insight_totals(insights: dict) -> dict:
        return {
            metric["name"]: metric["values"][0]["value"]
            for metric in insights["data"]
            if metric["values"]
        }
