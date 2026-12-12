from urllib.parse import quote

import httpx

from .exceptions import SentryError


def issue_path(organization: str, issue_id: str) -> str:
    """The path of the issue ``issue_id`` of the organization with the slug ``organization``."""
    return f"/organizations/{quote(organization, safe='')}/issues/{quote(issue_id, safe='')}/"


class SentryClient:
    """Sentry's API, as one API token. Each call names the organization by its slug, sends
    Sentry's JSON as it is, and returns Sentry's answer. A list call returns the items of each
    page of the list, in order."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/0"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        return (await self.send(method, path, **values)).json()

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """Sentry's answer to one request. A list reads the cursor of its next page here,
        because ``request`` reads only the JSON of the answer."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response
        try:
            message = response.json()["detail"]
        except ValueError:
            # A proxy in front of Sentry answers some failures with no JSON.
            message = response.reason_phrase
        except (KeyError, TypeError):
            # Sentry refuses a field of a write under the name of the field, as in
            # {"status": [...]}, and some requests with a list of messages.
            message = response.text
        raise SentryError(
            f"Sentry answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )

    async def list_results(self, path: str, params: dict | None = None) -> list[dict]:
        """The items of each page of the list at ``path``, in order. The ``Link`` header of a
        page names the cursor of the next page, and says whether that page holds results."""
        response = await self.send("GET", path, params=params)
        results = response.json()
        while response.links["next"]["results"] == "true":
            params = {**(params or {}), "cursor": response.links["next"]["cursor"]}
            response = await self.send("GET", path, params=params)
            results += response.json()
        return results

    async def list_projects(self, organization: str) -> list[dict]:
        """``GET /api/0/organizations/{organization}/projects/``"""
        return await self.list_results(f"/organizations/{quote(organization, safe='')}/projects/")

    async def list_issues(self, organization: str, params: dict | None = None) -> list[dict]:
        """The issues that ``params``, Sentry's query parameters, find, such as
        ``{"project": ["4505"], "query": "is:unresolved"}``:
        ``GET /api/0/organizations/{organization}/issues/``."""
        return await self.list_results(
            f"/organizations/{quote(organization, safe='')}/issues/", params
        )

    async def get_issue(self, organization: str, issue_id: str) -> dict:
        """``GET /api/0/organizations/{organization}/issues/{issue_id}/``"""
        return await self.request("GET", issue_path(organization, issue_id))

    async def get_event(
        self, organization: str, issue_id: str, event_id: str = "recommended"
    ) -> dict:
        """The event ``event_id`` of the issue, with its stack traces and its metadata as
        Sentry gives them. ``event_id`` is the id of an event, or ``"latest"``, ``"oldest"``
        or ``"recommended"``, the event that Sentry shows for the issue:
        ``GET /api/0/organizations/{organization}/issues/{issue_id}/events/{event_id}/``."""
        return await self.request(
            "GET", f"{issue_path(organization, issue_id)}events/{quote(event_id, safe='')}/"
        )

    async def update_issue(self, organization: str, issue_id: str, body: dict) -> dict:
        """Set the fields of ``body`` on the issue, such as ``{"status": "resolved"}``, and
        return the issue: ``PUT /api/0/organizations/{organization}/issues/{issue_id}/``. An
        update that runs again sets the same values."""
        return await self.request("PUT", issue_path(organization, issue_id), json=body)
