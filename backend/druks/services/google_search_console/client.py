from urllib.parse import quote

from druks.services.google import GoogleClient, GoogleError

# The most rows that Google gives in one answer.
PAGE_SIZE = 25_000
# The most rows that Google gives when a query names no rowLimit.
DEFAULT_ROW_LIMIT = 1_000


class GoogleSearchConsoleClient(GoogleClient):
    """Two calls of the Search Console API, on the properties that the person can open. Each
    sends Google's JSON as it is, and returns the properties or the rows of Google's answer."""

    async def list_sites(self) -> list[dict]:
        """The properties of the person, each with its ``siteUrl`` and the ``permissionLevel``
        of the person: ``GET /webmasters/v3/sites``. Google gives no data of a property whose
        ``permissionLevel`` is ``siteUnverifiedUser``."""
        answer = await self.request("GET", "/webmasters/v3/sites")
        # Google leaves out siteEntry when the person has no property.
        return answer.get("siteEntry", [])

    async def query_search_analytics(self, site_url: str, body: dict) -> list[dict]:
        """The rows of the query ``body`` on the property ``site_url``:
        ``POST /webmasters/v3/sites/{siteUrl}/searchAnalytics/query``. ``site_url`` is the
        ``siteUrl`` of a property as ``list_sites`` gives it, such as ``https://example.com/``
        or ``sc-domain:example.com``. ``body`` holds Google's request fields, such as
        ``startDate``, ``endDate``, ``dimensions`` and ``dimensionFilterGroups``. As Google
        does, the call returns at most ``rowLimit`` rows from ``startRow``. For a ``rowLimit``
        above 25,000, it reads the rows in pages with ``startRow``, and stops at a page that
        holds fewer rows than it asked for."""
        path = f"/webmasters/v3/sites/{quote(site_url, safe='')}/searchAnalytics/query"
        row_limit = body.get("rowLimit", DEFAULT_ROW_LIMIT)
        if row_limit <= 0:
            raise GoogleError("rowLimit must be positive.")
        start_row = body.get("startRow", 0)
        rows: list[dict] = []
        while len(rows) < row_limit:
            page_limit = min(row_limit - len(rows), PAGE_SIZE)
            body = {**body, "rowLimit": page_limit, "startRow": start_row + len(rows)}
            # Google leaves out rows when no row matches.
            page = (await self.request("POST", path, json=body)).get("rows", [])
            rows += page
            if len(page) < page_limit:
                break
        return rows
