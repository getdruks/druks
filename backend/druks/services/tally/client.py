from urllib.parse import quote

import httpx

from druks.settings import get_settings

from .exceptions import TallyError

# A key answers in the version of the API of the day that someone made it, unless a request
# names a version. In this version, GET /forms gives the forms in pages.
TALLY_VERSION = "2025-02-01"
PAGE_SIZE = 500


class TallyClient:
    """Tally's API, as one API key. Each call sends Tally's JSON as it is, and returns Tally's
    answer."""

    def __init__(self, host: str, api_key: str, webhook_secret: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}", "tally-version": TALLY_VERSION}
        self.webhook_secret = webhook_secret

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            # Tally answers a delete with no body.
            return response.json() if response.content else {}
        # Tally documents no shape of its error body, so the message quotes the body as it is.
        reason = response.text or response.reason_phrase
        raise TallyError(
            f"Tally answered {method} {self.url}{path} with HTTP {response.status_code}: {reason}"
        )

    async def list_forms(self) -> list[dict]:
        """Each form that the API key reaches: ``GET /forms``, page after page."""
        page = await self.request("GET", "/forms", params={"page": 1, "limit": PAGE_SIZE})
        forms = page["items"]
        while page["hasMore"]:
            params = {"page": page["page"] + 1, "limit": PAGE_SIZE}
            page = await self.request("GET", "/forms", params=params)
            forms += page["items"]
        return forms

    async def get_form(self, form_id: str) -> dict:
        """The form with its settings and its blocks: ``GET /forms/{form_id}``."""
        return await self.request("GET", f"/forms/{quote(form_id, safe='')}")

    async def create_webhook(self, form_id: str) -> dict:
        """Make Tally send each new submission of the form ``form_id`` to Druks, signed with
        the webhook signing secret of the card: ``POST /webhooks``. A create that runs again
        adds a second webhook."""
        return await self.request(
            "POST",
            "/webhooks",
            json={
                "formId": form_id,
                "url": f"{get_settings().urls.webhook_base}/_external/tally/events/",
                "eventTypes": ["FORM_RESPONSE"],
                "signingSecret": self.webhook_secret,
            },
        )

    async def delete_webhook(self, webhook_id: str) -> None:
        """``DELETE /webhooks/{webhook_id}``. A delete that runs again raises TallyError with
        HTTP 404."""
        await self.request("DELETE", f"/webhooks/{quote(webhook_id, safe='')}")
