import asyncio
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from operator import itemgetter
from tempfile import TemporaryFile
from typing import BinaryIO
from urllib.parse import quote

import httpx

from druks.files import File
from druks.services.client import ServiceClient

from .exceptions import PostizError

MEDIA_NETWORKS = {"instagram", "instagram-standalone", "tiktok", "youtube"}
POST_SETTINGS = {
    "instagram": {"post_type": "post"},
    "instagram-standalone": {"post_type": "post"},
    "x": {"who_can_reply_post": "everyone"},
    "tiktok": {
        "content_posting_method": "DIRECT_POST",
        "privacy_level": "PUBLIC_TO_EVERYONE",
        "comment": True,
        "duet": True,
        "stitch": True,
        "autoAddMusic": "no",
        "brand_content_toggle": False,
        "brand_organic_toggle": False,
    },
}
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
    calls = (
        "list_due_results",
        "get_channel",
        "upload_file",
        "create_post",
        "create_draft",
        "schedule_post",
        "get_post",
    )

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

    async def get_channel(self, channel_id: str) -> dict:
        """Give the name and the network of the channel ``channel_id``, whether Postiz disabled it
        and whether a post on its network needs media."""
        for channel in await self.list_integrations():
            if channel["id"] == channel_id:
                network = channel["identifier"]
                return {
                    "name": channel["name"],
                    "network": network,
                    "is_disabled": channel["disabled"],
                    "needs_media": network in MEDIA_NETWORKS,
                }
        raise PostizError(f"Postiz has no channel '{channel_id}'. Check the channel ID.")

    async def create_connect_link(self, integration: str, redirect_url: str = "") -> str:
        """A page of Postiz, valid for one hour, where a person connects a channel of the
        network ``integration``, such as ``linkedin`` or ``x``: ``POST /integrations/connect``.
        Postiz sends the person to ``redirect_url`` after."""
        body = {"integration": integration}
        if redirect_url:
            body["redirectUrl"] = redirect_url
        return (await self.request("POST", "/integrations/connect", json=body))["url"]

    async def upload(
        self, name: str, content: bytes | BinaryIO, content_type: str | None = None
    ) -> dict:
        """Store a picture or a video in the organization's media: ``POST /upload``. A post
        names the ``id`` and the ``path`` of the answer in its ``image``."""
        return await self.request("POST", "/upload", files={"file": (name, content, content_type)})

    async def upload_file(self, file: File) -> dict:
        """Upload a file of the app. Give its ``media_id`` and ``media_path`` in Postiz."""
        # HTTPX reads a multipart file synchronously. A video can be too large for memory.
        with TemporaryFile() as content:
            async for chunk in file.stream():
                await asyncio.to_thread(content.write, chunk)
            content.seek(0)
            media = await self.upload(file.name, content, file.content_type)
        return {"media_id": media["id"], "media_path": media["path"]}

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

    async def create_draft(
        self,
        channel_id: str,
        text: str,
        media_id: str = "",
        media_path: str = "",
        cover_path: str = "",
        title: str = "",
        publish_at: str = "",
    ) -> dict:
        """Make a draft for one channel and give its ``post_id`` for ``schedule_post``."""
        channel = await self.get_channel(channel_id)
        network = channel["network"]
        images = []

        if media_id or media_path or cover_path:
            if not media_id or not media_path:
                raise PostizError("The upload is incomplete. Give 'media_id' and 'media_path'.")
            media = {"id": media_id, "path": media_path}

            if cover_path:
                media["thumbnail"] = cover_path
            images.append(media)
        elif channel["needs_media"]:
            raise PostizError(f"A post on {network} needs media. Give 'media_id' and 'media_path'.")

        settings = {"__type": network, **POST_SETTINGS.get(network, {})}

        if network == "youtube":
            settings |= {"type": "public", "title": (title or text.partition("\n")[0])[:100]}
        body = {
            "type": "draft",
            "date": publish_at or datetime.now(UTC).isoformat(),
            "shortLink": False,
            "tags": [],
            "posts": [
                {
                    "integration": {"id": channel_id},
                    "value": [{"content": text, "image": images}],
                    "settings": settings,
                }
            ],
        }
        [created] = await self.request("POST", "/posts", json=body)
        return {"post_id": created["postId"]}

    async def list_posts(self, start_date: str, end_date: str) -> list[dict]:
        """The posts from ``start_date`` to ``end_date``, two ISO 8601 times: ``GET
        /posts``."""
        params = {"startDate": start_date, "endDate": end_date}
        return (await self.request("GET", "/posts", params=params))["posts"]

    async def get_post(self, post_id: str) -> dict:
        """Read the state of a post and the key, URL and time of the live post."""
        now = datetime.now(UTC)
        posts = await self.list_posts(
            (now - timedelta(days=30)).isoformat(), (now + timedelta(days=1)).isoformat()
        )

        for post in posts:
            if post["id"] == post_id:
                return {
                    "state": post["state"],
                    "error": post.get("error"),
                    "live_post": self._get_live_post(post),
                    "url": post.get("releaseURL"),
                    "published_at": post["publishDate"] if post["state"] == "PUBLISHED" else None,
                }
        raise PostizError(f"Postiz does not list the post '{post_id}'. Check its ID and date.")

    async def schedule_post(self, post_id: str) -> dict:
        """Schedule a draft for its saved time and give the ``state`` that it reached. Keep
        a queued or published post as it is."""
        post = await self.get_post(post_id)
        state, error = post["state"], post["error"]

        if state == "DRAFT":
            scheduled = await self.request(
                "PUT", f"/posts/{quote(post_id, safe='')}/status", json={"status": "schedule"}
            )
            state, error = scheduled["state"], scheduled.get("error")
        if state not in ("QUEUE", "PUBLISHED"):
            raise PostizError(
                f"Postiz did not schedule '{post_id}'. Check the post. {error or state}"
            )
        return {"state": state}

    @staticmethod
    def _get_live_post(post: dict) -> str | None:
        live_id = post.get("releaseId")

        if post["state"] != "PUBLISHED" or not live_id or live_id == "missing":
            return
        network = post["integration"]["providerIdentifier"].partition("-")[0]

        if network == "facebook":
            # Facebook gives a post of a page the ID <page ID>_<post ID>.
            live_id = live_id.rpartition("_")[2]
        if network == "tiktok" and not live_id.isdigit():
            # TikTok gives a temporary ID while it checks the post.
            return
        return f"{network}:{live_id}"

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
        A TikTok post gives no result until its ID contains only digits.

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
                and not post.get("intervalInDays")
                and (live_post := self._get_live_post(post))
            ):
                due_at = published + timedelta(hours=reached[0])
                due.append(
                    {
                        "id": post["id"],
                        "live_post": live_post,
                        "hours": reached[-1],
                        "due_at": due_at,
                    }
                )
        due.sort(key=itemgetter("due_at"))
        sent, waiting = due[:RESULTS_PER_POLL], due[RESULTS_PER_POLL:]
        results = []
        for each in sent:
            totals = {}
            for series in await self.get_post_analytics(each["id"]):
                for point in sorted(series["data"], key=itemgetter("date")):
                    with suppress(TypeError, ValueError):
                        totals[series["label"]] = float(point["total"])
            results.append(
                {
                    "live_post": each["live_post"],
                    "hours": each["hours"],
                    "observed_at": datetime.now(UTC),
                    **{
                        figure: next((totals[label] for label in labels if label in totals), None)
                        for figure, labels in FIGURES.items()
                    },
                }
            )
        done = {**position["done"], **{each["id"]: each["hours"] for each in sent}}
        found = {post["id"] for post in posts}
        position = {
            "since": (waiting[0]["due_at"] if waiting else now).isoformat(),
            "done": {post_id: age for post_id, age in done.items() if post_id in found},
        }
        return position, results
