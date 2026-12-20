from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from operator import itemgetter
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import PostizError

RESULTS_PER_POLL = 10
# Each figure of a result, and the labels that the networks give it in Postiz.
FIGURES = {
    "views": ("Views", "Impressions"),
    "likes": ("Likes", "Reactions"),
    "comments": ("Comments", "Replies"),
    "shares": ("Shares", "Retweets"),
}


class PostizClient(ServiceClient):
    """The public API of one Postiz organization, as its API key."""

    name = "Postiz"
    error = PostizError
    calls = ("list_due_results", "create_post")

    def __init__(self, api_url: str, api_key: str) -> None:
        self.url = f"{api_url}/public/v1"
        # Postiz takes the key as it is, with no scheme such as Bearer.
        self.headers = {"authorization": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if "msg" in error:
            return error["msg"]
        # A refused body names each invalid field in a list.
        message = error["message"]
        if isinstance(message, list):
            return "; ".join(message)
        # A refused post names its channel beside the message.
        return f"{error['name']}: {message}" if "name" in error else message

    async def get_me(self) -> dict:
        """The organization of the key, as ``{"organization": {"id", "name"}, "user": None}``:
        ``GET /me``."""
        return await self.request("GET", "/me")

    async def list_integrations(self) -> list[dict]:
        """The channels of the organization: ``GET /integrations``. Each channel has the
        ``id`` that a post names, its network in ``identifier``, and ``disabled``."""
        return await self.request("GET", "/integrations")

    async def create_connect_link(self, integration: str, redirect_url: str = "") -> str:
        """A page of Postiz, valid for one hour, where a person connects a channel of the
        network ``integration``, such as ``linkedin`` or ``x``: ``POST /integrations/connect``.
        Postiz sends the person to ``redirect_url`` after."""
        body = {"integration": integration}
        if redirect_url:
            body["redirectUrl"] = redirect_url
        return (await self.request("POST", "/integrations/connect", json=body))["url"]

    async def upload(self, name: str, content: bytes) -> dict:
        """Store a picture or a video in the organization's media: ``POST /upload``. A post
        names the ``id`` and the ``path`` of the answer in its ``image``."""
        return await self.request("POST", "/upload", files={"file": (name, content)})

    async def create_post(self, post: dict) -> dict:
        """Create the posts of ``post``, Postiz's body of ``POST /posts``, such as ``{"type":
        "schedule", "date": "2027-01-04T09:00:00Z", "shortLink": False, "tags": [], "posts":
        [{"integration": {"id": ...}, "value": [{"content": "Hello", "image": []}],
        "settings": {"__type": "linkedin"}}]}``. Return each post that Postiz created in
        ``posts``, in the order of Postiz's answer, with its ``postId`` as ``post_id`` and its
        ``integration``. Postiz counts each call against the hourly limit of the
        organization, so a request that runs again counts again and creates its posts
        again."""
        created_posts = await self.request("POST", "/posts", json=post)
        return {
            "posts": [
                {"post_id": created_post["postId"], "integration": created_post["integration"]}
                for created_post in created_posts
            ]
        }

    async def list_posts(self, start_date: str, end_date: str) -> list[dict]:
        """The posts from ``start_date`` to ``end_date``, two ISO 8601 times: ``GET
        /posts``."""
        params = {"startDate": start_date, "endDate": end_date}
        return (await self.request("GET", "/posts", params=params))["posts"]

    async def delete_post(self, post_id: str) -> None:
        """Delete the post ``post_id`` with each post of its group: ``DELETE /posts/{id}``."""
        await self.request("DELETE", f"/posts/{quote(post_id, safe='')}")

    async def get_post_analytics(self, post_id: str) -> list[dict] | dict:
        """The figures of the post ``post_id``, the ``id`` of the post in Postiz, over the last
        seven days: ``GET /analytics/post/{id}``. Each figure has a ``label``, such as
        ``Likes``, and in ``data`` a ``total`` for each ``date``. Postiz answers an empty list
        when the network did not give the figures, and ``{"missing": True}`` in place of a
        list for a post with the ``releaseId`` ``missing``."""
        return await self.request(
            "GET", f"/analytics/post/{quote(post_id, safe='')}", params={"date": 7}
        )

    async def list_due_results(
        self, position: dict | None, *, hours: Sequence[float] = (48, 168)
    ) -> tuple[dict, list[dict]]:
        """The results of the published posts that reached an age in ``hours`` after
        ``position``, and the position after them. An age counts from the ``publishDate`` of
        the post. A post with no ``releaseId``, or with the ``releaseId`` ``missing``, gives no
        result. Neither does a post that repeats: Postiz lists it once for each time that it
        repeats, each with the same ``id`` and the ``releaseId`` of the last time, so no age
        of it has figures of its own. A post that reached more than one age gives one result,
        for the newest age, because Postiz has only the figures of now. A poll reads the
        figures of at most ``RESULTS_PER_POLL`` posts, the posts that became due first, and
        the rest come with the next position. Without a position, the position of now and no
        result, so a post gives no result for an age that it reached before.

        The position holds ``since``: each age that a post reached before it is done. It is
        the time of the poll when no post waits, and else the time when the first waiting
        post became due. It also holds ``done``, the newest age done of each post that the
        search of the poll found, so that no poll gives an age twice."""
        now = datetime.now(UTC)
        if not position:
            return {"since": now.isoformat(), "done": {}}, []
        ages = sorted(hours)
        since = datetime.fromisoformat(position["since"])
        posts = await self.list_posts(
            (since - timedelta(hours=ages[-1])).isoformat(),
            (now - timedelta(hours=ages[0])).isoformat(),
        )
        due = []
        for post in posts:
            published = datetime.fromisoformat(post["publishDate"])
            reached = [
                age
                for age in ages
                if age > position["done"].get(post["id"], 0)
                and since <= published + timedelta(hours=age) <= now
            ]
            if (
                reached
                and post["state"] == "PUBLISHED"
                and post.get("releaseId")
                and post["releaseId"] != "missing"
                and not post.get("intervalInDays")
            ):
                due_at = published + timedelta(hours=reached[0])
                due.append({"post": post, "hours": reached[-1], "due_at": due_at})
        due.sort(key=itemgetter("due_at"))
        sent, waiting = due[:RESULTS_PER_POLL], due[RESULTS_PER_POLL:]
        results = []
        for each in sent:
            post = each["post"]
            network = post["integration"]["providerIdentifier"].partition("-")[0]
            live_id = post["releaseId"]
            if network == "facebook":
                # Facebook gives a post of a page the ID <page ID>_<post ID>.
                live_id = live_id.rpartition("_")[2]
            totals = {}
            for series in await self.get_post_analytics(post["id"]):
                for point in sorted(series["data"], key=itemgetter("date")):
                    with suppress(TypeError, ValueError):
                        totals[series["label"]] = float(point["total"])
            results.append(
                {
                    "live_post": f"{network}:{live_id}",
                    "hours": each["hours"],
                    "observed_at": datetime.now(UTC),
                    **{
                        figure: next((totals[label] for label in labels if label in totals), None)
                        for figure, labels in FIGURES.items()
                    },
                }
            )
        done = {**position["done"], **{each["post"]["id"]: each["hours"] for each in sent}}
        found = {post["id"] for post in posts}
        position = {
            "since": (waiting[0]["due_at"] if waiting else now).isoformat(),
            "done": {post_id: age for post_id, age in done.items() if post_id in found},
        }
        return position, results
