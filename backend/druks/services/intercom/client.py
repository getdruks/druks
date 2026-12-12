from urllib.parse import quote

import httpx

from .exceptions import IntercomError

# Without the header, Intercom answers in the version that the app sets in the Developer Hub.
INTERCOM_VERSION = "2.18"
# The most conversations that Intercom gives in one page of a search.
PAGE_SIZE = 150


class IntercomClient:
    """Intercom's REST API, as the access token of one app. Each call sends Intercom's JSON as
    it is, and returns Intercom's answer."""

    def __init__(self, host: str, access_token: str) -> None:
        self.url = f"https://{host}"
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Intercom-Version": INTERCOM_VERSION,
        }

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = "; ".join(
                f"{error['code']}: {error['message']}" for error in response.json()["errors"]
            )
        except (ValueError, KeyError):
            # A proxy in front of Intercom answers some failures with no JSON.
            message = response.reason_phrase
        raise IntercomError(
            f"Intercom answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def search_conversations(self, body: dict) -> list[dict]:
        """The conversations that the ``query`` of ``body`` finds, in the order of its
        ``sort``: ``POST /conversations/search``. The client sets the ``pagination`` of
        ``body``, and returns the conversations of each page of the result."""
        pagination = {"per_page": PAGE_SIZE}
        page = await self.request(
            "POST", "/conversations/search", json={**body, "pagination": pagination}
        )
        conversations = page["conversations"]
        while next_page := page["pages"].get("next"):
            pagination = {**pagination, "starting_after": next_page["starting_after"]}
            page = await self.request(
                "POST", "/conversations/search", json={**body, "pagination": pagination}
            )
            conversations += page["conversations"]
        return conversations

    async def get_conversation(self, conversation_id: str, params: dict | None = None) -> dict:
        """The conversation with its parts: ``GET /conversations/{conversation_id}``.
        ``params`` are Intercom's query parameters, such as ``{"display_as": "plaintext"}``.
        Without ``page`` in them, Intercom gives the 500 most recent parts."""
        return await self.request(
            "GET", f"/conversations/{quote(conversation_id, safe='')}", params=params
        )

    async def get_contact(self, contact_id: str) -> dict:
        """``GET /contacts/{contact_id}``"""
        return await self.request("GET", f"/contacts/{quote(contact_id, safe='')}")

    async def reply(self, conversation_id: str, body: dict) -> dict:
        """Add the part ``body`` to the conversation, and return the conversation:
        ``POST /conversations/{conversation_id}/reply``. ``body`` names the admin who writes
        the part in ``admin_id``, and its ``message_type``: ``comment`` for a reply to the
        contact, or ``note`` for a note that only teammates see. A reply that runs again adds
        the part again."""
        return await self.request(
            "POST", f"/conversations/{quote(conversation_id, safe='')}/reply", json=body
        )
