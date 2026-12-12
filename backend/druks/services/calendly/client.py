from urllib.parse import quote

import httpx

from druks.settings import get_settings

from .exceptions import CalendlyError

# The most items that Calendly gives in one page of a list.
PAGE_SIZE = 100


class CalendlyClient:
    """Calendly's API v2, as one personal access token. Each call sends Calendly's JSON as it
    is, and returns Calendly's answer. Calendly names each resource by its URI, such as
    ``https://api.calendly.com/users/AAAAAAAAAAAAAAAA``, and a call takes a resource by that
    URI. A list call returns the items of each page of the list, in order."""

    def __init__(self, host: str, api_key: str, webhook_secret: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.webhook_secret = webhook_secret

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            # Calendly answers a delete with no body.
            return response.json() if response.content else {}
        try:
            error = response.json()
            message = f"{error['title']}: {error['message']}"
            # Calendly gives the reason of each refused parameter in details, and the scopes
            # that the token lacks in required_scopes.
            for detail in error.get("details", []):
                if parameter := detail.get("parameter"):
                    message += f" {parameter}: {detail['message']}"
                else:
                    message += f" {detail['message']}"
            if scopes := error.get("required_scopes"):
                message += f" Required scopes: {', '.join(scopes)}."
        except (ValueError, KeyError):
            # A proxy in front of Calendly answers some failures with no JSON.
            message = response.reason_phrase
        raise CalendlyError(
            f"Calendly answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_collection(self, path: str, params: dict) -> list[dict]:
        """The items of each page of the collection at ``path``, in order. The client sets
        ``count`` and ``page_token``. Calendly also gives the URL of the next page, and the
        client never follows it, so that the access token goes only to the host of the
        client."""
        params = {**params, "count": PAGE_SIZE}
        page = await self.request("GET", path, params=params)
        items = page["collection"]
        while page_token := page["pagination"]["next_page_token"]:
            page = await self.request("GET", path, params={**params, "page_token": page_token})
            items += page["collection"]
        return items

    async def get_current_user(self) -> dict:
        """The user of the token, with its ``uri`` and the URI of its
        ``current_organization``: ``GET /users/me``."""
        return (await self.request("GET", "/users/me"))["resource"]

    async def list_event_types(self, params: dict) -> list[dict]:
        """The event types that ``params``, Calendly's query parameters, find:
        ``GET /event_types``. ``params`` names a ``user`` or an ``organization`` by its URI,
        such as ``{"user": user["uri"], "active": True}``."""
        return await self.list_collection("/event_types", params)

    async def list_scheduled_events(self, params: dict) -> list[dict]:
        """The scheduled events that ``params``, Calendly's query parameters, find:
        ``GET /scheduled_events``. ``params`` names a ``user``, an ``organization`` or a
        ``group`` by its URI, such as ``{"user": user["uri"], "status": "active"}``. Calendly
        gives the events of an organization or of a group only to an admin."""
        return await self.list_collection("/scheduled_events", params)

    async def list_invitees(self, event_uri: str, params: dict | None = None) -> list[dict]:
        """The invitees of the scheduled event ``event_uri``:
        ``GET /scheduled_events/{uuid}/invitees``. ``params`` are Calendly's query
        parameters, such as ``{"status": "active"}``."""
        uuid = event_uri.rsplit("/", 1)[-1]
        return await self.list_collection(
            f"/scheduled_events/{quote(uuid, safe='')}/invitees", params or {}
        )

    async def create_scheduling_link(self, event_type_uri: str) -> dict:
        """A link that books one meeting of the event type ``event_type_uri``, with its
        ``booking_url``: ``POST /scheduling_links``. Calendly takes no idempotency key, so a
        create that runs again makes a second link. A link that books nothing expires after
        90 days."""
        answer = await self.request(
            "POST",
            "/scheduling_links",
            json={"max_event_count": 1, "owner": event_type_uri, "owner_type": "EventType"},
        )
        return answer["resource"]

    async def create_webhook_subscription(self, body: dict) -> dict:
        """Make Calendly send each new and each canceled invitee to Druks, signed with the
        webhook signing key of the card: ``POST /webhook_subscriptions``. ``body`` holds
        Calendly's ``scope``, and the URIs of the ``organization`` and of the ``user`` or the
        ``group``. The client sets the ``url``, the ``events`` and the ``signing_key``.
        Calendly keeps one subscription of a user for each URL, so a create that runs again
        raises CalendlyError with HTTP 409."""
        answer = await self.request(
            "POST",
            "/webhook_subscriptions",
            json={
                **body,
                "url": f"{get_settings().urls.webhook_base}/_external/calendly/events/",
                "events": ["invitee.created", "invitee.canceled"],
                "signing_key": self.webhook_secret,
            },
        )
        return answer["resource"]

    async def delete_webhook_subscription(self, webhook_uri: str) -> None:
        """``DELETE /webhook_subscriptions/{uuid}`` of the subscription ``webhook_uri``. A
        delete that runs again raises CalendlyError with HTTP 404."""
        uuid = webhook_uri.rsplit("/", 1)[-1]
        await self.request("DELETE", f"/webhook_subscriptions/{quote(uuid, safe='')}")
