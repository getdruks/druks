import base64
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ConfluenceError


class ConfluenceClient(ServiceClient):
    """Confluence's REST API v2 of the site with the cloud ID ``cloud_id``, through Atlassian's
    API gateway, as an Atlassian account and an API token of it. The gateway takes a token with
    scopes, and the site's own address does not. Each call returns Confluence's answer as it
    is. Confluence takes no idempotency key."""

    name = "Confluence"
    error = ConfluenceError

    def __init__(self, cloud_id: str, email: str, api_key: str) -> None:
        self.url = f"https://api.atlassian.com/ex/confluence/{quote(cloud_id, safe='')}/wiki/api/v2"
        credentials = base64.b64encode(f"{email}:{api_key}".encode()).decode()
        self.headers = {"Authorization": f"Basic {credentials}"}

    def get_error_message(self, response: httpx.Response) -> str:
        errors = response.json()["errors"]
        return "; ".join(f"{error['code']}: {error['title']}" for error in errors)

    async def list_spaces(self, params: dict | None = None) -> list[dict]:
        """The spaces that ``params``, Confluence's query parameters, find, such as
        ``{"keys": "ENG"}``: ``GET /spaces``."""
        return await self.list_results("/spaces", params)

    async def list_pages(self, params: dict | None = None) -> list[dict]:
        """The pages that ``params``, Confluence's query parameters, find, such as
        ``{"space-id": "65538", "title": "Runbook"}``: ``GET /pages``."""
        return await self.list_results("/pages", params)

    async def list_results(self, path: str, params: dict | None = None) -> list[dict]:
        """The results of each part of the list at ``path``. The ``Link`` header of an answer
        names the next part with a cursor."""
        response = await self.send("GET", path, params=params)
        results = response.json()["results"]
        while link := response.links.get("next"):
            # The client reads only the cursor of the link, so the token goes to the gateway only.
            cursor = httpx.URL(link["url"]).params["cursor"]
            response = await self.send("GET", path, params={**(params or {}), "cursor": cursor})
            results += response.json()["results"]
        return results

    async def get_page(self, page_id: str, body_format: str = "storage") -> dict:
        """The page ``page_id``, with its body in ``body_format`` under ``body``:
        ``GET /pages/{id}``. ``version.number`` is the number of its current version."""
        return await self.request(
            "GET", f"/pages/{quote(page_id, safe='')}", params={"body-format": body_format}
        )

    async def create_page(
        self,
        space_id: str,
        title: str,
        body: str,
        *,
        parent_id: str = "",
        representation: str = "storage",
    ) -> dict:
        """Publish the page ``title`` in the space ``space_id``, under the page ``parent_id``
        when one is given: ``POST /pages``. ``body`` is in ``representation``. A call that
        runs again sends the page again."""
        page = {
            "spaceId": space_id,
            "status": "current",
            "title": title,
            "body": {"representation": representation, "value": body},
        }
        if parent_id:
            page["parentId"] = parent_id
        return await self.request("POST", "/pages", json=page)

    async def update_page(
        self, page_id: str, title: str, body: str, version: int, *, representation: str = "storage"
    ) -> dict:
        """Publish a new version of the page ``page_id``: ``PUT /pages/{id}``. ``version`` is
        the number of the new version, one more than the number that ``get_page`` gives.
        ``body`` is in ``representation``. A call that runs again sends the version again."""
        page = {
            "id": page_id,
            "status": "current",
            "title": title,
            "body": {"representation": representation, "value": body},
            "version": {"number": version},
        }
        return await self.request("PUT", f"/pages/{quote(page_id, safe='')}", json=page)
