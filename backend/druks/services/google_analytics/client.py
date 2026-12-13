from urllib.parse import quote

from druks.services.google import GoogleClient

# The most rows that Google gives in one answer of a report.
PAGE_SIZE = 250_000


def property_path(property_id: str) -> str:
    """The path of the property ``property_id``, such as ``"123456789"``."""
    return f"/v1beta/properties/{quote(property_id, safe='')}"


class GoogleAnalyticsClient(GoogleClient):
    """Three calls of the Google Analytics Data API, each on one property. Each sends Google's
    JSON as it is, and returns Google's answer."""

    async def run_report(self, property_id: str, body: dict) -> dict:
        """The report that ``body`` asks for, of the property ``property_id``:
        ``POST /v1beta/properties/{property_id}:runReport``. ``body`` holds Google's request
        fields, such as ``dateRanges``, ``dimensions``, ``metrics``, ``dimensionFilter``,
        ``orderBys``, ``limit`` and ``offset``. With a ``limit``, the client makes one request.
        Without one, it asks for pages of 250,000 rows from ``offset`` until it holds the
        remaining rows or receives an empty page. It returns the rows with the metadata
        of the last response."""
        path = f"{property_path(property_id)}:runReport"
        if "limit" in body:
            return await self.request("POST", path, json=body)
        body = {**body, "limit": PAGE_SIZE}
        report = await self.request("POST", path, json=body)
        start = int(body.get("offset", 0))
        rows = report.get("rows", [])
        while report.get("rows") and start + len(rows) < report["rowCount"]:
            report = await self.request("POST", path, json={**body, "offset": start + len(rows)})
            rows.extend(report.get("rows", []))
        if rows:
            report["rows"] = rows
        return report

    async def run_realtime_report(self, property_id: str, body: dict) -> dict:
        """The realtime report that ``body`` asks for, of the property ``property_id``:
        ``POST /v1beta/properties/{property_id}:runRealtimeReport``. ``body`` holds Google's
        request fields, such as ``dimensions``, ``metrics``, ``minuteRanges`` and ``limit``.
        A realtime report takes no ``offset``, so the client makes one request."""
        path = f"{property_path(property_id)}:runRealtimeReport"
        return await self.request("POST", path, json=body)

    async def get_metadata(self, property_id: str) -> dict:
        """The dimensions and the metrics that a report of the property ``property_id`` can
        name, its custom ones included: ``GET /v1beta/properties/{property_id}/metadata``. The
        property ``"0"`` gives the ones that every property has."""
        return await self.request("GET", f"{property_path(property_id)}/metadata")
