from urllib.parse import quote

import httpx

from .exceptions import PipedriveError

# The most items that Pipedrive gives in one page of a search.
SEARCH_PAGE_SIZE = 100


class PipedriveClient:
    """Version 2 of the Pipedrive API, at the company domain of one company, as the API token
    of one user. Each call sends Pipedrive's JSON as it is, and returns the ``data`` of
    Pipedrive's answer. A search returns the items of each page, in order."""

    def __init__(self, company_domain: str, api_key: str) -> None:
        self.url = f"https://{company_domain}.pipedrive.com"
        self.headers = {"x-api-token": api_key}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = response.json()["error"]
        except (ValueError, KeyError):
            # Cloudflare in front of Pipedrive answers some refusals with an HTML page, such as
            # the requests of a client that goes on after HTTP 429.
            message = response.reason_phrase
        raise PipedriveError(
            f"Pipedrive answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_items(self, path: str, term: str, params: dict | None) -> list[dict]:
        """The items of each page of the search at ``path`` for ``term``, in order. Each item
        holds the record that the search found as ``item``, and its ``result_score``."""
        params = {**(params or {}), "term": term, "limit": SEARCH_PAGE_SIZE}
        page = await self.request("GET", path, params=params)
        items = page["data"]["items"]
        while cursor := page["additional_data"]["next_cursor"]:
            page = await self.request("GET", path, params={**params, "cursor": cursor})
            items += page["data"]["items"]
        return items

    async def search_persons(self, term: str, params: dict | None = None) -> list[dict]:
        """The persons that ``term`` finds by name, email, phone, notes and custom fields:
        ``GET /api/v2/persons/search``. ``params`` holds Pipedrive's other parameters, such as
        ``{"fields": "email", "exact_match": True}``."""
        return await self.list_items("/api/v2/persons/search", term, params)

    async def search_organizations(self, term: str, params: dict | None = None) -> list[dict]:
        """The organizations that ``term`` finds by name, address, notes and custom fields:
        ``GET /api/v2/organizations/search``. ``params`` holds Pipedrive's other parameters,
        such as ``{"fields": "name"}``."""
        return await self.list_items("/api/v2/organizations/search", term, params)

    async def get_person(self, person_id: int) -> dict:
        """The person ``person_id``: ``GET /api/v2/persons/{id}``."""
        path = f"/api/v2/persons/{quote(str(person_id), safe='')}"
        return (await self.request("GET", path))["data"]

    async def get_organization(self, organization_id: int) -> dict:
        """The organization ``organization_id``: ``GET /api/v2/organizations/{id}``."""
        path = f"/api/v2/organizations/{quote(str(organization_id), safe='')}"
        return (await self.request("GET", path))["data"]

    async def create_deal(self, body: dict) -> dict:
        """``POST /api/v2/deals``, and return the deal. Pipedrive takes no idempotency key, so
        a create that runs again makes a second deal."""
        return (await self.request("POST", "/api/v2/deals", json=body))["data"]

    async def update_deal(self, deal_id: int, body: dict) -> dict:
        """``PATCH /api/v2/deals/{id}``, and return the deal."""
        path = f"/api/v2/deals/{quote(str(deal_id), safe='')}"
        return (await self.request("PATCH", path, json=body))["data"]

    async def create_activity(self, body: dict) -> dict:
        """``POST /api/v2/activities``, and return the activity. ``deal_id`` in ``body`` links
        it to a deal, and a participant with ``primary`` links it to a person. Pipedrive takes
        no idempotency key, so a create that runs again makes a second activity."""
        return (await self.request("POST", "/api/v2/activities", json=body))["data"]
