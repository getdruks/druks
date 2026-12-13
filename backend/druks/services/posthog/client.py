from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import PosthogError


class PosthogClient(ServiceClient):
    """Read one PostHog project with a personal API key."""

    name = "PostHog"
    error = PosthogError
    # PostHog runs a query for up to 10 seconds, after up to 30 seconds in the queue of the
    # project.
    timeout = httpx.Timeout(60.0, connect=5.0)

    def __init__(self, api_host: str, project_id: str, api_key: str) -> None:
        self.url = f"https://{api_host}/api/projects/{project_id}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if "query_status" in error:
            # PostHog answers a failed asynchronous query with its status.
            return error["query_status"]["error_message"]
        return f"{error['code']}: {error['detail']}"

    async def get_project(self) -> dict:
        """The ID, name and time zone of the project from ``GET /api/projects/{project_id}/``."""
        project = await self.request("GET", "/")
        return {key: project[key] for key in ("id", "name", "timezone")}

    async def list_insights(self, params: dict | None = None) -> list[dict]:
        """The insights of the project that ``params``, PostHog's query parameters, find, such
        as ``{"saved": True, "basic": True}``: ``GET /api/projects/{project_id}/insights/``.
        The call sends the ``offset`` of PostHog's ``next`` link and not the link, so the key
        goes only to the host of the card."""
        params = params or {}
        page = await self.request("GET", "/insights/", params=params)
        insights = page["results"]
        while page["next"]:
            offset = httpx.URL(page["next"]).params["offset"]
            page = await self.request("GET", "/insights/", params={**params, "offset": offset})
            insights += page["results"]
        return insights

    async def query(self, query: dict, *, refresh: str = "blocking") -> dict:
        """Run ``query``, a query of PostHog such as ``{"kind": "HogQLQuery", "query": "select
        event, count() from events where timestamp > now() - interval 1 day group by event
        limit 10"}``, and return PostHog's answer: ``POST /api/projects/{project_id}/query/``.
        ``refresh`` is PostHog's mode of execution. With ``"async"``, PostHog can answer with a
        ``query_status`` that is not ``complete``, whose ``id`` ``get_query_status`` takes. A
        query that runs again reads the data again."""
        return await self.request("POST", "/query/", json={"query": query, "refresh": refresh})

    async def get_query_status(self, query_id: str) -> dict:
        """PostHog's answer that holds the ``query_status`` of the asynchronous query
        ``query_id``: ``GET /api/projects/{project_id}/query/{query_id}/``. A status that is
        ``complete`` holds PostHog's answer to the query in ``results``. A query that failed
        raises PosthogError."""
        return await self.request("GET", f"/query/{quote(query_id, safe='')}/")
