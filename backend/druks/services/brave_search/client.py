import httpx

from druks.services.client import ServiceClient

from .exceptions import BraveSearchError


class BraveSearchClient(ServiceClient):
    """The Brave Search API, as one API key. Each call sends Brave's query parameters as they
    are, and returns Brave's answer."""

    name = "Brave Search"
    error = BraveSearchError
    # Brave answers a key that it does not know with 422 SUBSCRIPTION_TOKEN_INVALID.
    stopped_statuses = (401, 422)

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/res/v1"
        self.headers = {"x-subscription-token": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        # Brave can answer an error with no detail.
        detail = error.get("detail")
        return f"{error['code']}: {detail}" if detail else error["code"]

    async def search(self, query: str, params: dict | None = None) -> dict:
        """Brave's web search for ``query``: ``GET /res/v1/web/search``. ``params`` are Brave's
        other query parameters, such as ``{"count": 5, "country": "DE", "search_lang": "de",
        "safesearch": "strict", "freshness": "pw"}``. The answer holds each category of result
        that Brave found, such as ``web``, ``news`` and ``videos``. A page holds at most 20 web
        results, and Brave gives at most 10 pages, at ``offset`` 0 to 9."""
        return await self.request("GET", "/web/search", params={**(params or {}), "q": query})
