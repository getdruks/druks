import httpx

from druks.services.client import ServiceClient

from .constants import GRAPH_VERSION
from .exceptions import MetaError


class MetaClient(ServiceClient):
    """The Graph API of Meta, with one access token. Each Meta service calls the same API, and
    Meta refuses each request with the same error body, so the client of each Meta service
    makes its calls here."""

    name = "Meta"
    error = MetaError
    url = f"https://graph.facebook.com/{GRAPH_VERSION}"

    def __init__(self, access_token: str) -> None:
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        # Meta's message holds the code and the title of the error, its details the cause.
        message = error["message"]
        if details := error.get("error_data", {}).get("details"):
            message = f"{message}: {details}"
        return message

    async def list_pages(self) -> list[dict]:
        """Each Page that the person of the access token granted to the Meta app, with its
        ``access_token``, the ``tasks`` of the person on it, and its
        ``instagram_business_account`` when an account is linked to it."""
        pages = []
        params = {"fields": "id,tasks,access_token,instagram_business_account"}
        while True:
            answer = await self.request("GET", "/me/accounts", params=params)
            pages += answer["data"]
            if "next" not in answer.get("paging", {}):
                return pages
            params = {**params, "after": answer["paging"]["cursors"]["after"]}

    async def subscribe(self, page_id: str) -> None:
        """Subscribe the Meta app to the Page ``page_id``, whose access token the client has.
        Without the subscription, Meta sends no event of the Page, and none of the Instagram
        account that is linked to it."""
        await self.request(
            "POST", f"/{page_id}/subscribed_apps", params={"subscribed_fields": "feed"}
        )
