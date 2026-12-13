import httpx

from druks.services.client import ServiceClient

from .exceptions import ExaError


class ExaClient(ServiceClient):
    """Exa's API, with one API key. Each call sends Exa's JSON as it is, and returns Exa's
    answer."""

    name = "Exa"
    error = ExaError
    # Exa crawls a page live for up to 90 seconds, as the livecrawlTimeout of a call asks.
    timeout = httpx.Timeout(100.0, connect=5.0)

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"x-api-key": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['tag']}: {error['error']}"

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
