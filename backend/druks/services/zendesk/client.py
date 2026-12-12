from urllib.parse import quote

import httpx

from .exceptions import ZendeskError

# The most tickets that an export of a search gives in one page.
SEARCH_PAGE_SIZE = 1000
# The most comments that Zendesk gives in one page.
COMMENTS_PAGE_SIZE = 100


def ticket_path(ticket_id: int) -> str:
    """The API path of the ticket ``ticket_id``."""
    return f"/api/v2/tickets/{quote(str(ticket_id), safe='')}"


def check_comment(body: dict) -> None:
    """Refuse a comment of ``body`` that does not say whether the requester sees it. Zendesk
    gives such a comment the ``public`` of the first comment of the ticket, so an internal note
    could reach the requester."""
    comment = body["ticket"].get("comment")
    if comment and "public" not in comment:
        raise ValueError(
            'A comment must say whether the requester sees it. Add "public": false for an '
            'internal note, or "public": true for a reply.'
        )


class ZendeskClient:
    """Zendesk's Ticketing API at one account, as the user who approved the install. Each call
    sends Zendesk's JSON as it is, and returns Zendesk's answer. A search and a list return the
    items of each page, in order."""

    def __init__(self, subdomain: str, access_token: str) -> None:
        self.url = f"https://{subdomain}.zendesk.com"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            error = response.json()
            reasons = [error["error"], error.get("description", "")]
            reasons += [
                f"{field}: {problem['description']}"
                for field, problems in error.get("details", {}).items()
                for problem in problems
            ]
            message = ": ".join(reason for reason in reasons if reason)
        except (ValueError, KeyError, TypeError):
            # Zendesk answers an error of its API layer, not of a record, in plain text.
            message = response.reason_phrase
        raise ZendeskError(
            f"Zendesk answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_pages(self, path: str, key: str, params: dict) -> list[dict]:
        """The items under ``key`` of each page at ``path``, in order. The client asks the host
        of the account for the page after each cursor, and does not follow the address of the
        next page that an answer names, so the access token goes to no other host."""
        page = await self.request("GET", path, params=params)
        items = page[key]
        while page["meta"]["has_more"]:
            cursor = {"page[after]": page["meta"]["after_cursor"]}
            page = await self.request("GET", path, params={**params, **cursor})
            items += page[key]
        return items

    async def search_tickets(self, query: str) -> list[dict]:
        """The tickets that ``query`` finds, in the order that Zendesk created them:
        ``GET /api/v2/search/export``. ``query`` is Zendesk's search syntax, such as
        ``status:open requester:ana@example.com``. Zendesk keeps the cursor of a page for one
        hour."""
        return await self.list_pages(
            "/api/v2/search/export",
            "results",
            {"query": query, "filter[type]": "ticket", "page[size]": SEARCH_PAGE_SIZE},
        )

    async def get_ticket(self, ticket_id: int) -> dict:
        """``GET /api/v2/tickets/{ticket_id}``. The ``updated_at`` of the ticket is the
        ``updated_stamp`` of an update that must not overwrite a change made since."""
        return await self.request("GET", ticket_path(ticket_id))

    async def list_comments(self, ticket_id: int) -> list[dict]:
        """The comments of the ticket, oldest first:
        ``GET /api/v2/tickets/{ticket_id}/comments``."""
        return await self.list_pages(
            f"{ticket_path(ticket_id)}/comments", "comments", {"page[size]": COMMENTS_PAGE_SIZE}
        )

    async def create_ticket(self, body: dict, *, idempotency_key: str) -> dict:
        """Create the ticket of ``body``, and return Zendesk's answer, which holds the ticket:
        ``POST /api/v2/tickets``. The ``comment`` of the ticket is its description, and says
        ``public``. Zendesk creates one ticket for each ``idempotency_key`` in two hours. A
        create with the same key and the same body gets the first answer."""
        check_comment(body)
        return await self.request(
            "POST", "/api/v2/tickets", json=body, headers={"Idempotency-Key": idempotency_key}
        )

    async def update_ticket(self, ticket_id: int, body: dict, *, updated_stamp: str = "") -> dict:
        """Set the fields that ``body`` holds on the ticket, and add its ``comment``, which says
        ``public``: ``PUT /api/v2/tickets/{ticket_id}``. With ``updated_stamp``, the
        ``updated_at`` of the ticket as the caller read it, Zendesk refuses the update with HTTP
        409 when someone changed the ticket since. Zendesk documents an idempotency key only
        for a create, so an update that runs again adds its comment again."""
        check_comment(body)
        if updated_stamp:
            ticket = {**body["ticket"], "safe_update": True, "updated_stamp": updated_stamp}
            body = {**body, "ticket": ticket}
        return await self.request("PUT", ticket_path(ticket_id), json=body)
