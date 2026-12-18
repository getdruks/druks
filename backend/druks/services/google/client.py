import httpx

from druks.services.client import ServiceClient

from .exceptions import GoogleError


class GoogleClient(ServiceClient):
    """A Google API on one host, as one sign-in. Every Google API refuses a request with
    the same error body, so the client of each Google service makes its calls here."""

    name = "Google"
    error = GoogleError

    def __init__(self, host: str, access_token: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["error"]["message"]

    def get_error(self, response: httpx.Response, message: str) -> GoogleError:
        return GoogleError(message, status_code=response.status_code)
