from urllib.parse import quote

import httpx

from .exceptions import SupabaseError

# The fields of an error of the Data API, of Storage, and of the gateway in front of them.
# Storage answers most refusals with HTTP 400, so its code names the refusal.
ERROR_FIELDS = ("code", "message", "details", "hint")


def table_path(table: str) -> str:
    """The Data API path of the table ``table``."""
    return f"/rest/v1/{quote(table, safe='')}"


def object_path(bucket: str, path: str) -> str:
    """The Storage path of the object at ``path``, such as ``leads/ana.csv``, in the bucket
    ``bucket``."""
    return f"/storage/v1/object/{quote(bucket, safe='')}/{quote(path, safe='/')}"


class SupabaseClient:
    """The Data API and Storage of one Supabase project, with a secret key of the project. Each
    call sends Supabase's JSON or the bytes of an object as they are, and returns Supabase's
    answer."""

    def __init__(self, url: str, api_key: str) -> None:
        self.url = url
        # As Supabase's Python client does, so a legacy service_role key works too. Supabase
        # takes a secret key as the bearer token only when the apikey header holds the same key.
        self.headers = {"apikey": api_key, "Authorization": f"Bearer {api_key}"}

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """Supabase's answer to one request, such as the bytes of an object. A refusal raises
        SupabaseError."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response
        try:
            error = response.json()
        except ValueError:
            # The gateway in front of Supabase answers some failures with no JSON.
            error = {}
        message = ": ".join(error[name] for name in ERROR_FIELDS if error.get(name))
        raise SupabaseError(
            f"Supabase answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message or response.reason_phrase}"
        )

    async def request(self, method: str, path: str, **values) -> list[dict] | dict:
        return (await self.send(method, path, **values)).json()

    async def select(self, table: str, params: dict | None = None) -> list[dict]:
        """The rows of ``table`` that ``params``, PostgREST's query parameters, find, such as
        ``{"select": "id,email", "email": "eq.ana@example.com"}``. With ``limit``, the rows of
        one request. Without it, every row: Supabase answers with at most the Max rows of the
        project, so the client asks for the rows after the last answer until an answer holds
        none."""
        path = table_path(table)
        params = params or {}
        if "limit" in params:
            return await self.request("GET", path, params=params)
        rows = []
        while page := await self.request("GET", path, params={**params, "offset": len(rows)}):
            rows += page
        return rows

    async def insert(self, table: str, rows: list[dict], *, on_conflict: str = "") -> list[dict]:
        """Add ``rows`` to ``table``, and return them as the table holds them. With
        ``on_conflict``, the columns of a unique constraint, such as ``"email"``, a row that
        matches a row of the table updates that row instead."""
        prefer = "return=representation"
        params = {}
        if on_conflict:
            prefer += ",resolution=merge-duplicates"
            params["on_conflict"] = on_conflict
        return await self.request(
            "POST", table_path(table), params=params, headers={"Prefer": prefer}, json=rows
        )

    async def update(self, table: str, params: dict, values: dict) -> list[dict]:
        """Set ``values`` on each row of ``table`` that ``params``, PostgREST's filters, find,
        such as ``{"email": "eq.ana@example.com"}``, and return those rows."""
        return await self.request(
            "PATCH",
            table_path(table),
            params=params,
            headers={"Prefer": "return=representation"},
            json=values,
        )

    async def upload(
        self, bucket: str, path: str, content: bytes, content_type: str, *, upsert: bool = True
    ) -> dict:
        """Write ``content``, of the type ``content_type``, to the object at ``path`` in
        ``bucket`` in one request, and return Storage's answer, which holds the ``Key`` of the
        object. With ``upsert``, the upload replaces an object at ``path``. Without it, Storage
        refuses the upload when an object is at ``path``."""
        return await self.request(
            "POST",
            object_path(bucket, path),
            headers={"Content-Type": content_type, "x-upsert": str(upsert).lower()},
            content=content,
        )

    async def download(self, bucket: str, path: str) -> bytes:
        """The content of the object at ``path`` in ``bucket``."""
        return (await self.send("GET", object_path(bucket, path))).content
