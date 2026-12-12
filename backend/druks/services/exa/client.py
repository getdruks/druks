import httpx

from .exceptions import ExaError


class ExaClient:
    """Exa's API, with one API key. Each call sends Exa's JSON as it is, and returns Exa's
    answer."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"x-api-key": api_key}

    async def request(self, method: str, path: str, **values) -> dict:
        # Exa crawls a page live for up to 90 seconds, as the livecrawlTimeout of a call asks.
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(100.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            error = response.json()
            message = f"{error['tag']}: {error['error']}"
        except (ValueError, KeyError):
            # A proxy in front of Exa answers some failures with no JSON.
            message = response.reason_phrase
        raise ExaError(
            f"Exa answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )

    async def search(self, query: str, num_results: int, body: dict | None = None) -> dict:
        """At most ``num_results`` results of Exa for ``query``: ``POST /search``. ``body``
        holds Exa's other fields, such as ``includeDomains``, ``startPublishedDate`` and
        ``contents``."""
        return await self.request(
            "POST", "/search", json={**(body or {}), "query": query, "numResults": num_results}
        )

    async def get_contents(self, body: dict) -> dict:
        """The contents of the pages that ``body`` names in ``urls`` or ``ids``:
        ``POST /contents``. Exa answers a page that it could not read in ``statuses``, and
        the call does not raise."""
        return await self.request("POST", "/contents", json=body)
