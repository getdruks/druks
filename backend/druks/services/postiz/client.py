from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import PostizError


class PostizClient(ServiceClient):
    """The public API of one Postiz organization, as its API key."""

    name = "Postiz"
    error = PostizError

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

    async def create_post(self, post: dict) -> list[dict]:
        """Create the posts of ``post``, Postiz's body of ``POST /posts``, such as ``{"type":
        "schedule", "date": "2027-01-04T09:00:00Z", "shortLink": False, "tags": [], "posts":
        [{"integration": {"id": ...}, "value": [{"content": "Hello", "image": []}],
        "settings": {"__type": "linkedin"}}]}``. Postiz answers with the ``postId`` and the
        ``integration`` of each post. Postiz counts each call against the hourly limit of the
        organization, so a request that runs again counts again and creates its posts
        again."""
        return await self.request("POST", "/posts", json=post)

    async def list_posts(self, start_date: str, end_date: str) -> list[dict]:
        """The posts from ``start_date`` to ``end_date``, two ISO 8601 times: ``GET
        /posts``."""
        params = {"startDate": start_date, "endDate": end_date}
        return (await self.request("GET", "/posts", params=params))["posts"]

    async def delete_post(self, post_id: str) -> None:
        """Delete the post ``post_id`` with each post of its group: ``DELETE /posts/{id}``."""
        await self.request("DELETE", f"/posts/{quote(post_id, safe='')}")
