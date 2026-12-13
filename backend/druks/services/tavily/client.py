import httpx

from druks.services.client import ServiceClient

from .exceptions import TavilyError


class TavilyClient(ServiceClient):
    """Tavily's API, as one API key. Each call sends Tavily's JSON as it is, and returns
    Tavily's answer. The ``options`` of a call are the other fields of Tavily's request, such
    as ``include_domains``."""

    name = "Tavily"
    error = TavilyError
    # Tavily answers an extract within its timeout option, at most 60 seconds.
    timeout = httpx.Timeout(70.0, connect=5.0)

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        try:
            return response.json()["detail"]["error"]
        except (KeyError, TypeError):
            # Tavily refuses a field of the wrong type with HTTP 422 and a list of errors.
            return response.text

    async def search(
        self, query: str, options: dict | None = None, *, max_results: int, search_depth: str
    ) -> dict:
        """At most ``max_results`` results of Tavily for ``query``, at ``search_depth``, such as
        ``"basic"``: ``POST /search``. The call always sends ``search_depth``, so Tavily's
        ``auto_parameters`` cannot raise it to ``"advanced"``, which costs more."""
        return await self.request(
            "POST",
            "/search",
            json={
                **(options or {}),
                "query": query,
                "max_results": max_results,
                "search_depth": search_depth,
            },
        )

    async def extract(
        self, urls: list[str], options: dict | None = None, *, extract_depth: str
    ) -> dict:
        """The content of the pages at ``urls``, at most 20, at ``extract_depth``, such as
        ``"basic"``: ``POST /extract``. Tavily answers a page that it could not read in
        ``failed_results``, with its ``url`` and ``error``, and the call does not raise."""
        return await self.request(
            "POST",
            "/extract",
            json={**(options or {}), "urls": urls, "extract_depth": extract_depth},
        )
