import httpx

from .exceptions import MicrosoftError


class MicrosoftClient:
    """Microsoft Graph, as one sign-in. Every Graph API refuses a request with the same error
    body and pages a list with the same next link, so the client of each Microsoft service
    makes its calls here."""

    def __init__(self, host: str, access_token: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """Graph's answer to one request, such as the bytes of a file. A refusal raises
        MicrosoftError."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response
        try:
            error = response.json()["error"]
            message = f"{error['code']}: {error['message']}"
        except (ValueError, KeyError):
            # A gateway in front of Graph answers some failures with no JSON.
            message = response.reason_phrase
        raise MicrosoftError(
            f"Microsoft answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def request(self, method: str, path: str, **values) -> dict:
        response = await self.send(method, path, **values)
        # Graph answers some calls, such as a send, with no body.
        return response.json() if response.content else {}

    async def get_next_page(self, next_link: str) -> dict:
        """The page that ``next_link``, the ``@odata.nextLink`` of a page, names."""
        # The token of the sign-in goes only to Graph.
        if not next_link.startswith(f"{self.url}/"):
            raise MicrosoftError(f"The next link {next_link} does not lead to {self.url}")
        return await self.request("GET", next_link.removeprefix(self.url))
