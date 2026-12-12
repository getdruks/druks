import httpx

from .exceptions import TavilyError

# Tavily answers an extract within its timeout option, at most 60 seconds.
TIMEOUT = httpx.Timeout(70.0, connect=5.0)


class TavilyClient:
    """Tavily's API, as one API key. Each call sends Tavily's JSON as it is, and returns
    Tavily's answer. The ``options`` of a call are the other fields of Tavily's request, such
    as ``include_domains``."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(headers=self.headers, timeout=TIMEOUT) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = response.json()["detail"]["error"]
        except ValueError:
            # A proxy in front of Tavily answers some failures with no JSON.
            message = response.reason_phrase
        except (KeyError, TypeError):
            # Tavily refuses a field of the wrong type with HTTP 422 and a list of errors.
            message = response.text
        raise TavilyError(
            f"Tavily answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )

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
