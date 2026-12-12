from urllib.parse import quote

import httpx

from .exceptions import AirtableError


def table_path(base_id: str, table: str) -> str:
    """The path of ``table``, the ID or the name of a table of the base ``base_id``."""
    return f"/v0/{quote(base_id, safe='')}/{quote(table, safe='')}"


class AirtableClient:
    """Airtable's Web API, as one personal access token. Each call sends Airtable's JSON as it
    is, and returns Airtable's answer. A list call returns the items of each page of the list,
    in order."""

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
            error = response.json()["error"]
        except (ValueError, KeyError):
            # A proxy in front of Airtable answers some failures with no JSON.
            error = response.reason_phrase
        if isinstance(error, dict):
            # Airtable names an error by a string, or by a type and most often a message.
            error = ": ".join(error[key] for key in ("type", "message") if key in error)
        raise AirtableError(
            f"Airtable answered {method} {self.url}{path} with HTTP {response.status_code}: {error}"
        )

    async def list_items(self, method: str, path: str, key: str, **values) -> list[dict]:
        """The ``key`` items of each page of the list that ``method`` reads at ``path``, in
        order. Airtable takes the offset of a GET in its query, and of a POST in its body."""
        part = "params" if method == "GET" else "json"
        page = await self.request(method, path, **values)
        items = page[key]
        while "offset" in page:
            values[part] = {**values.get(part, {}), "offset": page["offset"]}
            page = await self.request(method, path, **values)
            items += page[key]
        return items

    async def list_bases(self) -> list[dict]:
        """The bases that the token reaches: ``GET /v0/meta/bases``."""
        return await self.list_items("GET", "/v0/meta/bases", "bases")

    async def list_tables(self, base_id: str) -> list[dict]:
        """Each table of ``base_id``, with its fields and its views:
        ``GET /v0/meta/bases/{base_id}/tables``."""
        schema = await self.request("GET", f"/v0/meta/bases/{quote(base_id, safe='')}/tables")
        return schema["tables"]

    async def list_records(self, base_id: str, table: str, body: dict | None = None) -> list[dict]:
        """The records of ``table`` that ``body`` selects, such as with ``filterByFormula``:
        ``POST /v0/{base_id}/{table}/listRecords``. Airtable takes a URL of at most 16,000
        characters, so the client sends the parameters of the list in the body."""
        return await self.list_items(
            "POST", f"{table_path(base_id, table)}/listRecords", "records", json=body or {}
        )

    async def create_records(self, base_id: str, table: str, body: dict) -> dict:
        """Make the records of ``body``, at most 10: ``POST /v0/{base_id}/{table}``. A create
        that runs again makes the records again."""
        return await self.request("POST", table_path(base_id, table), json=body)

    async def update_records(self, base_id: str, table: str, body: dict) -> dict:
        """Change the fields that ``body`` names on its records, at most 10:
        ``PATCH /v0/{base_id}/{table}``."""
        return await self.request("PATCH", table_path(base_id, table), json=body)
