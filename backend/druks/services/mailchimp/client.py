import hashlib
from urllib.parse import quote

import httpx

from .exceptions import MailchimpError

# The most audiences that Mailchimp gives in one page.
PAGE_SIZE = 1000


def member_path(list_id: str, email_address: str) -> str:
    """The path of the member with ``email_address`` in the audience ``list_id``. Mailchimp
    names a member by the MD5 hash of its email address in lower case."""
    subscriber_hash = hashlib.md5(email_address.lower().encode()).hexdigest()
    return f"/lists/{quote(list_id, safe='')}/members/{subscriber_hash}"


class MailchimpClient:
    """Mailchimp's Marketing API, as one API key. Each call sends Mailchimp's JSON as it is, and
    returns Mailchimp's answer. Mailchimp's API calls an audience a list, and its id
    ``list_id``."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/3.0"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """Mailchimp's answer to one request. A refusal raises MailchimpError."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response
        try:
            error = response.json()
            message = f"{error['title']}: {error['detail']}"
        except (ValueError, KeyError):
            # Mailchimp's CDN answers a request that timed out with an HTML page.
            message = response.reason_phrase
        raise MailchimpError(
            f"Mailchimp answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def request(self, method: str, path: str, **values) -> dict:
        return (await self.send(method, path, **values)).json()

    async def list_audiences(self, params: dict | None = None) -> list[dict]:
        """The audiences of the account that ``params``, Mailchimp's query parameters, find,
        from each page: ``GET /3.0/lists``. The client sets ``count`` and ``offset``."""
        query = {**(params or {}), "count": PAGE_SIZE}
        page = await self.request("GET", "/lists", params={**query, "offset": 0})
        audiences = page["lists"]
        # A page that holds fewer audiences than the count is the last.
        while len(page["lists"]) == PAGE_SIZE:
            page = await self.request("GET", "/lists", params={**query, "offset": len(audiences)})
            audiences += page["lists"]
        return audiences

    async def get_member(self, list_id: str, email_address: str) -> dict:
        """The member with ``email_address`` in the audience ``list_id``, with its ``status``:
        ``GET /3.0/lists/{list_id}/members/{subscriber_hash}``."""
        return await self.request("GET", member_path(list_id, email_address))

    async def upsert_member(
        self, list_id: str, email_address: str, body: dict | None = None, *, status_if_new: str
    ) -> dict:
        """Update the member with ``email_address`` in the audience ``list_id`` with ``body``,
        or add the member with the status ``status_if_new`` when the audience does not hold
        it: ``PUT /3.0/lists/{list_id}/members/{subscriber_hash}``. The client sends no
        ``status``, so a member that the audience holds keeps its status, such as
        ``unsubscribed``. Put ``status`` in ``body`` only to change it."""
        return await self.request(
            "PUT",
            member_path(list_id, email_address),
            json={**(body or {}), "email_address": email_address, "status_if_new": status_if_new},
        )

    async def set_member_tags(self, list_id: str, email_address: str, body: dict) -> None:
        """Add each tag of ``body`` with the status ``active`` to the member with
        ``email_address`` in the audience ``list_id``, and remove each tag with the status
        ``inactive``: ``POST /3.0/lists/{list_id}/members/{subscriber_hash}/tags``."""
        await self.send("POST", f"{member_path(list_id, email_address)}/tags", json=body)

    async def create_campaign(self, body: dict) -> dict:
        """``POST /3.0/campaigns``. Mailchimp takes no idempotency key, so a create that runs
        again makes a second campaign."""
        return await self.request("POST", "/campaigns", json=body)

    async def update_campaign(self, campaign_id: str, body: dict) -> dict:
        """``PATCH /3.0/campaigns/{campaign_id}``"""
        return await self.request("PATCH", f"/campaigns/{quote(campaign_id, safe='')}", json=body)

    async def set_campaign_content(self, campaign_id: str, body: dict) -> dict:
        """Set the content of the campaign ``campaign_id``, such as its ``html``:
        ``PUT /3.0/campaigns/{campaign_id}/content``."""
        return await self.request(
            "PUT", f"/campaigns/{quote(campaign_id, safe='')}/content", json=body
        )
