import httpx

from .exceptions import GoogleError


class GoogleClient:
    """A Google API on one host, as one sign-in. Every Google API refuses a request with
    the same error body, so the client of each Google service makes its calls here."""

    def __init__(self, host: str, access_token: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    async def request(self, method: str, path: str, **values) -> dict:
        return (await self.send(method, path, **values)).json()

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """Google's answer to one request. A call that reads the content of a file reads it
        here, because ``request`` reads the answer as JSON."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError):
            # Google's front end answers some failures with an HTML page.
            message = response.reason_phrase
        raise GoogleError(
            f"Google answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )
