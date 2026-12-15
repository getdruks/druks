import base64
import itertools

import httpx

from druks.services.client import ServiceClient

from .exceptions import WordpressError


class WordpressClient(ServiceClient):
    """The REST API of one WordPress site, as the user of one application password. Each call
    returns WordPress's answer as it is, so a post keeps its status, its slug, the IDs of its
    categories and tags, and its content rendered as HTML, with the raw content in the edit
    context."""

    name = "WordPress"
    error = WordpressError

    def __init__(self, domain: str, username: str, application_password: str) -> None:
        self.url = f"https://{domain}/wp-json"
        credentials = base64.b64encode(f"{username}:{application_password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {credentials}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['code']}: {error['message']}"

    async def list_posts(self, params: dict | None = None) -> list[dict]:
        """Each post that WordPress's query parameters ``params`` select, such as
        ``{"status": "draft", "context": "edit"}``, from every page of ``GET /wp/v2/posts``."""
        posts = []
        for page in itertools.count(1):
            response = await self.send(
                "GET", "/wp/v2/posts", params={**(params or {}), "per_page": 100, "page": page}
            )
            posts += response.json()
            if page >= int(response.headers["X-WP-TotalPages"]):
                return posts

    async def get_post(self, post_id: int, params: dict | None = None) -> dict:
        """The post ``post_id``: ``GET /wp/v2/posts/<id>``. ``params`` are WordPress's query
        parameters, such as ``{"context": "edit"}`` for the raw content."""
        return await self.request("GET", f"/wp/v2/posts/{post_id}", params=params)

    async def create_draft(self, fields: dict) -> dict:
        """A new draft with WordPress's post ``fields``, such as ``title``, ``content``,
        ``slug``, ``categories``, ``tags`` and ``featured_media``: ``POST /wp/v2/posts``. The
        client sets ``status`` to ``draft``. A call that runs again creates another draft."""
        return await self.request("POST", "/wp/v2/posts", json={**fields, "status": "draft"})

    async def update_draft(self, post_id: int, fields: dict) -> dict:
        """The draft ``post_id`` with new ``fields``, as for ``create_draft``:
        ``POST /wp/v2/posts/<id>``. The client first reads the post and refuses one that is not
        a draft, and it sends no ``status``, so an edit never takes a published post offline.
        Another editor can still publish the post between the read and the write."""
        if "status" in fields:
            raise ValueError("update_draft keeps the status of the post; publish_post publishes.")
        post = await self.get_post(post_id, {"context": "edit"})
        if post["status"] != "draft":
            raise WordpressError(f"The post {post_id} is {post['status']}, not a draft.")
        return await self.request("POST", f"/wp/v2/posts/{post_id}", json=fields)

    async def upload_media(self, filename: str, content: bytes) -> dict:
        """The media item that WordPress makes of the file ``content``, such as an image, under
        the name ``filename``: ``POST /wp/v2/media``. Its ``id`` is the ``featured_media`` of a
        post, and its ``source_url`` the address of the file. A call that runs again uploads the
        file again, as another media item."""
        return await self.request("POST", "/wp/v2/media", files={"file": (filename, content)})

    async def publish_post(self, post_id: int) -> dict:
        """The post ``post_id``, published: ``POST /wp/v2/posts/<id>`` with ``status`` set to
        ``publish``. A call that runs again sends the status again."""
        return await self.request("POST", f"/wp/v2/posts/{post_id}", json={"status": "publish"})
