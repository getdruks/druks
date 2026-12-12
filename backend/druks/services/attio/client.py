from urllib.parse import quote

import httpx

from .exceptions import AttioError

PAGE_SIZE = 500


class AttioClient:
    """Attio's REST API, as one access token of a workspace. Each call sends Attio's JSON as it
    is, and returns Attio's answer. A query returns the records of each page, in order."""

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
            error = response.json()
            message = f"{error['code']}: {error['message']}"
        except (ValueError, KeyError):
            # A proxy in front of Attio answers some failures with no JSON.
            message = response.reason_phrase
        raise AttioError(
            f"Attio answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )

    async def query_records(self, object_id: str, body: dict | None = None) -> list[dict]:
        """The records of the object ``object_id`` that ``body`` finds, from each page:
        ``POST /v2/objects/{object}/records/query``. ``object_id`` is the id or the slug of the
        object, such as ``companies``. ``body`` holds Attio's ``filter`` and ``sorts``, and the
        client sets ``limit`` and ``offset``."""
        path = f"/v2/objects/{quote(object_id, safe='')}/records/query"
        query = {**(body or {}), "limit": PAGE_SIZE}
        page = await self.request("POST", path, json={**query, "offset": 0})
        records = page["data"]
        # Attio gives no cursor. A page that holds fewer records than the limit is the last.
        while len(page["data"]) == PAGE_SIZE:
            page = await self.request("POST", path, json={**query, "offset": len(records)})
            records += page["data"]
        return records

    async def assert_record(
        self,
        object_id: str,
        matching_attribute: str,
        body: dict,
        *,
        multiselect_values: str = "replace",
    ) -> dict:
        """Update the record of ``object_id`` whose ``matching_attribute`` holds the value in
        ``body``, or make it when no record does: ``PUT /v2/objects/{object}/records``.
        ``multiselect_values`` is how Attio writes each multiselect attribute of a record that
        exists: ``"replace"`` or ``"add"``."""
        return await self.request(
            "PUT",
            f"/v2/objects/{quote(object_id, safe='')}/records",
            params={
                "matching_attribute": matching_attribute,
                "multiselect_values": multiselect_values,
            },
            json=body,
        )

    async def assert_entry(
        self, list_id: str, body: dict, *, multiselect_values: str = "replace"
    ) -> dict:
        """Update the entry of the record that ``body`` names in the list ``list_id``, or add the
        record to the list when it has no entry there: ``PUT /v2/lists/{list}/entries``.
        ``list_id`` is the id or the slug of the list. ``multiselect_values`` is as in
        ``assert_record``."""
        return await self.request(
            "PUT",
            f"/v2/lists/{quote(list_id, safe='')}/entries",
            params={"multiselect_values": multiselect_values},
            json=body,
        )

    async def create_note(self, body: dict) -> dict:
        """``POST /v2/notes``. Attio takes no idempotency key, so a create that runs again makes
        a second note."""
        return await self.request("POST", "/v2/notes", json=body)
