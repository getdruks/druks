import asyncio
from collections.abc import Sequence

import httpx

from . import exceptions

NOTION_VERSION = "2026-12-01"
RATE_LIMIT_ATTEMPTS = 3
PAGE_SIZE = 100


def get_retry_after(response: httpx.Response) -> int:
    """The seconds that a 429 asks the client to wait. Notion gives a whole number in
    ``Retry-After``. A proxy in front of Notion can give none, and then the wait is 1."""
    retry_after = response.headers.get("Retry-After", "")
    if retry_after.isdigit():
        return int(retry_after)
    return 1


class NotionClient:
    """Notion's API, as one connection. Each call sends Notion's JSON as it is, and returns
    Notion's answer. A list call returns the results of each page of the list, in order."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}", "Notion-Version": NOTION_VERSION}

    async def request(self, method: str, path: str, **values) -> dict:
        """Notion's answer to ``method`` on ``path``. Raise the ``NotionError`` that fits each
        answer that is not a success."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            for attempt in range(1, RATE_LIMIT_ATTEMPTS + 1):
                response = await http.request(method, f"{self.url}{path}", **values)
                if response.status_code != 429 or attempt == RATE_LIMIT_ATTEMPTS:
                    break
                await asyncio.sleep(get_retry_after(response))
        if response.is_success:
            return response.json()
        try:
            error = response.json()
            summary = f"{error['code']}: {error['message']}"
        except (ValueError, KeyError):
            # A proxy in front of Notion answers some failures with no JSON.
            error, summary = {}, response.reason_phrase
        message = (
            f"Notion answered {method} {self.url}{path} with HTTP {response.status_code}: {summary}"
        )
        facts = {
            "status": response.status_code,
            "code": error.get("code", ""),
            "request_id": error.get("request_id", ""),
        }
        if response.status_code == 429:
            retry_after = get_retry_after(response)
            raise exceptions.NotionRateLimitError(
                f"{message} Try again after {retry_after} seconds.",
                retry_after=retry_after,
                **facts,
            )
        if facts["code"] == "object_not_found":
            raise exceptions.NotionNotFoundError(
                f"{message} Share the page or the data source with the connection: in Notion, "
                "click ••• at the top right of the page, then Add connections.",
                **facts,
            )
        if facts["code"] == "validation_error":
            raise exceptions.NotionValidationError(message, **facts)
        if response.status_code == 401:
            raise exceptions.NotionError(
                f"{message} Paste the current API token of the connection on the Notion card.",
                **facts,
            )
        raise exceptions.NotionError(message, **facts)

    async def list_results(self, method: str, path: str, **values) -> list[dict]:
        """The results of each page of the list that ``method`` reads at ``path``, in order.
        Notion takes the page size and the cursor of a GET in its query, and of a POST in its
        body."""
        part = "params" if method == "GET" else "json"
        values[part] = {**values.get(part, {}), "page_size": PAGE_SIZE}
        page = await self.request(method, path, **values)
        results = page["results"]
        while page["has_more"]:
            values[part] = {**values[part], "start_cursor": page["next_cursor"]}
            page = await self.request(method, path, **values)
            results += page["results"]
        return results

    async def search(
        self, body: dict | None = None, *, filter_properties: Sequence[str] = ()
    ) -> list[dict]:
        """The pages and data sources shared with the connection that ``body`` finds:
        ``POST /v1/search``. A page holds its title property and each property that
        ``filter_properties`` names."""
        return await self.list_results(
            "POST",
            "/v1/search",
            params=[("filter_properties", name) for name in filter_properties],
            json=body or {},
        )

    async def get_page(self, page_id: str) -> dict:
        """The page with each of its properties: ``GET /v1/pages/{page_id}``."""
        return await self.request("GET", f"/v1/pages/{page_id}")

    async def list_block_children(self, block_id: str) -> list[dict]:
        """The first level of children of the block or the page ``block_id``:
        ``GET /v1/blocks/{block_id}/children``."""
        return await self.list_results("GET", f"/v1/blocks/{block_id}/children")

    async def query_data_source(
        self,
        data_source_id: str,
        body: dict | None = None,
        *,
        filter_properties: Sequence[str] = (),
    ) -> list[dict]:
        """The pages of the data source that ``body`` finds:
        ``POST /v1/data_sources/{data_source_id}/query``. A page holds its title property and
        each property that ``filter_properties`` names."""
        return await self.list_results(
            "POST",
            f"/v1/data_sources/{data_source_id}/query",
            params=[("filter_properties", name) for name in filter_properties],
            json=body or {},
        )

    async def create_page(self, body: dict) -> dict:
        """``POST /v1/pages``. A create that runs again makes a second page."""
        return await self.request("POST", "/v1/pages", json=body)

    async def update_page(self, page_id: str, body: dict) -> dict:
        """``PATCH /v1/pages/{page_id}``"""
        return await self.request("PATCH", f"/v1/pages/{page_id}", json=body)

    async def append_block_children(self, block_id: str, body: dict) -> dict:
        """Add the blocks of ``body``, at most 100, to the block or the page ``block_id``:
        ``PATCH /v1/blocks/{block_id}/children``. An append that runs again adds them again."""
        return await self.request("PATCH", f"/v1/blocks/{block_id}/children", json=body)
