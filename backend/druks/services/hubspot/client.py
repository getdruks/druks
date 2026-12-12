from collections.abc import Sequence
from urllib.parse import quote

import httpx

from .exceptions import HubspotError

# HubSpot names the version of its API in the path.
OBJECTS = "/crm/objects/2026-09"
# The most records that HubSpot gives in one page of a search.
PAGE_SIZE = 200


class HubspotClient:
    """HubSpot's CRM API, as one service key. Each call sends HubSpot's JSON as it is, and
    returns HubSpot's answer. A search returns the records of each page, in order."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = response.json()["message"]
        except (ValueError, KeyError):
            # HubSpot can leave any field out of its error, and a proxy in front of HubSpot
            # answers some failures with no JSON.
            message = response.reason_phrase
        if response.status_code == 401:
            # HubSpot answers 401 to each key that it does not accept, such as the old key of
            # a rotation once it expires.
            message += " Paste the current service key on the HubSpot card."
        raise HubspotError(
            f"HubSpot answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_results(self, path: str, body: dict) -> list[dict]:
        """The records of each page of the search at ``path``, in order. HubSpot finds at
        most 10,000 records for one search, and refuses the page after them."""
        body = {**body, "limit": PAGE_SIZE}
        page = await self.request("POST", path, json=body)
        results = page["results"]
        while "next" in page.get("paging", {}):
            body = {**body, "after": page["paging"]["next"]["after"]}
            page = await self.request("POST", path, json=body)
            results += page["results"]
        return results

    async def search_contacts(self, body: dict) -> list[dict]:
        """The contacts that ``body`` finds: ``POST /crm/objects/2026-09/contacts/search``.
        A contact holds HubSpot's default properties, unless ``properties`` in ``body`` names
        others."""
        return await self.list_results(f"{OBJECTS}/contacts/search", body)

    async def search_companies(self, body: dict) -> list[dict]:
        """The companies that ``body`` finds: ``POST /crm/objects/2026-09/companies/search``.
        A company holds HubSpot's default properties, unless ``properties`` in ``body`` names
        others."""
        return await self.list_results(f"{OBJECTS}/companies/search", body)

    async def get_contact(self, contact_id: str, properties: Sequence[str] = ()) -> dict:
        """The contact ``contact_id`` with each property that ``properties`` names:
        ``GET /crm/objects/2026-09/contacts/{contact_id}``. HubSpot gives ``None`` for a
        property with no value, and leaves out a name that is not a property."""
        return await self.request(
            "GET",
            f"{OBJECTS}/contacts/{quote(contact_id, safe='')}",
            params=[("properties", name) for name in properties],
        )

    async def get_company(self, company_id: str, properties: Sequence[str] = ()) -> dict:
        """The company ``company_id`` with each property that ``properties`` names:
        ``GET /crm/objects/2026-09/companies/{company_id}``. HubSpot gives ``None`` for a
        property with no value, and leaves out a name that is not a property."""
        return await self.request(
            "GET",
            f"{OBJECTS}/companies/{quote(company_id, safe='')}",
            params=[("properties", name) for name in properties],
        )

    async def create_deal(self, body: dict) -> dict:
        """``POST /crm/objects/2026-09/deals``. ``body`` holds the ``properties`` of the deal,
        and can hold its ``associations``. A create that runs again makes a second deal,
        unless a property with unique values refuses it."""
        return await self.request("POST", f"{OBJECTS}/deals", json=body)

    async def update_deal(self, deal_id: str, body: dict) -> dict:
        """``PATCH /crm/objects/2026-09/deals/{deal_id}``"""
        return await self.request("PATCH", f"{OBJECTS}/deals/{quote(deal_id, safe='')}", json=body)

    async def associate_deal(
        self, deal_id: str, object_type: str, object_id: str, types: list[dict]
    ) -> dict:
        """Associate the deal ``deal_id`` with the record ``object_id`` of ``object_type``,
        such as ``contacts`` or ``companies``, with each association type of ``types``:
        ``PUT /crm/objects/2026-09/deals/{deal_id}/associations/{object_type}/{object_id}``."""
        path = (
            f"{OBJECTS}/deals/{quote(deal_id, safe='')}/associations/"
            f"{quote(object_type, safe='')}/{quote(object_id, safe='')}"
        )
        return await self.request("PUT", path, json=types)
