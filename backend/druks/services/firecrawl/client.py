from urllib.parse import quote

import httpx

from .exceptions import FirecrawlError

# Firecrawl answers a scrape within its ``timeout`` option, at most 300 seconds.
TIMEOUT = httpx.Timeout(310.0, connect=5.0)


def crawl_path(crawl_id: str) -> str:
    """The path of the crawl ``crawl_id``."""
    return f"/v2/crawl/{quote(crawl_id, safe='')}"


class FirecrawlClient:
    """Firecrawl's API, version 2, as one team. Each call sends Firecrawl's JSON as it is, and
    returns Firecrawl's answer. The ``options`` of a call are the other fields of Firecrawl's
    request, such as ``formats``."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(headers=self.headers, timeout=TIMEOUT) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = response.json()["error"]
        except (ValueError, KeyError):
            # A proxy in front of Firecrawl answers some failures with no JSON.
            message = response.reason_phrase
        raise FirecrawlError(
            f"Firecrawl answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def scrape(self, url: str, options: dict | None = None) -> dict:
        """The content of the page at ``url``, in each format of ``options``, Markdown by
        default: ``POST /v2/scrape``."""
        return await self.request("POST", "/v2/scrape", json={**(options or {}), "url": url})

    async def map_site(self, url: str, options: dict | None = None) -> dict:
        """The links of the site at ``url``: ``POST /v2/map``."""
        return await self.request("POST", "/v2/map", json={**(options or {}), "url": url})

    async def start_crawl(self, url: str, options: dict | None = None, *, limit: int) -> dict:
        """Start a crawl of at most ``limit`` pages from ``url``: ``POST /v2/crawl``. Firecrawl
        answers with the ``id`` of the crawl, and crawls after the call returns. A start that
        runs again starts a second crawl."""
        return await self.request(
            "POST", "/v2/crawl", json={**(options or {}), "url": url, "limit": limit}
        )

    async def get_crawl(self, crawl_id: str) -> dict:
        """The status of the crawl ``crawl_id``, its counts, and the first part of its pages:
        ``GET /v2/crawl/{crawl_id}``."""
        return await self.request("GET", crawl_path(crawl_id))

    async def list_crawl_pages(self, crawl_id: str) -> list[dict]:
        """Each page that the crawl ``crawl_id`` scraped so far, in order. An answer of
        Firecrawl holds one part of the pages, and its ``next`` names the next part."""
        answer = await self.get_crawl(crawl_id)
        pages = answer["data"]
        # A running crawl also names a part after its last page, and that part is empty.
        while answer["data"] and answer.get("next"):
            # The client reads the path of ``next`` on its own host, so the key goes to
            # Firecrawl only.
            answer = await self.request("GET", httpx.URL(answer["next"]).raw_path.decode())
            pages += answer["data"]
        return pages

    async def get_crawl_errors(self, crawl_id: str) -> dict:
        """The pages that the crawl ``crawl_id`` could not scrape, each with its error, and the
        pages that robots.txt blocked: ``GET /v2/crawl/{crawl_id}/errors``."""
        return await self.request("GET", f"{crawl_path(crawl_id)}/errors")

    async def cancel_crawl(self, crawl_id: str) -> dict:
        """``DELETE /v2/crawl/{crawl_id}``. The crawl keeps the pages that it scraped."""
        return await self.request("DELETE", crawl_path(crawl_id))
