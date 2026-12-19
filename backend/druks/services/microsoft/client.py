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

    def get_error(self, response: httpx.Response, message: str) -> MicrosoftError:
        try:
            error = response.json()["error"]
            # Graph can give a more specific code in innerError, such as SyncStateNotFound in
            # BadRequest, and its docs tell a client to use the most specific code.
            code = error.get("innerError", {}).get("code") or error["code"]
        except (ValueError, KeyError):
            code = ""
        return MicrosoftError(message, status_code=response.status_code, code=code)

    async def get_next_page(self, next_link: str) -> dict:
        """The page that ``next_link`` names: the ``@odata.nextLink`` of a page, or the
        ``@odata.deltaLink`` of the last page of a delta."""
        # The token of the sign-in goes only to Graph.
        if not next_link.startswith(f"{self.url}/"):
            raise MicrosoftError(f"The next link {next_link} does not lead to {self.url}")
        return await self.request("GET", next_link.removeprefix(self.url))
