import httpx

from druks.services.client import ServiceClient

from .exceptions import MicrosoftError


class MicrosoftClient(ServiceClient):
    """Microsoft Graph, as one sign-in. Every Graph API refuses a request with the same error
    body and pages a list with the same next link, so the client of each Microsoft service
    makes its calls here."""

    name = "Microsoft"
    error = MicrosoftError

    def __init__(self, host: str, access_token: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        return f"{error['code']}: {error['message']}"

    async def get_next_page(self, next_link: str) -> dict:
        """The page that ``next_link``, the ``@odata.nextLink`` of a page, names."""
        # The token of the sign-in goes only to Graph.
        if not next_link.startswith(f"{self.url}/"):
            raise MicrosoftError(f"The next link {next_link} does not lead to {self.url}")
        return await self.request("GET", next_link.removeprefix(self.url))
