from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import SentryError

LOOKBACK = timedelta(hours=1)
ISSUES_PER_POLL = 50


def issue_path(organization: str, issue_id: str) -> str:
    """The path of the issue ``issue_id`` of the organization with the slug ``organization``."""
    return f"/organizations/{quote(organization, safe='')}/issues/{quote(issue_id, safe='')}/"


class SentryClient(ServiceClient):
    """Sentry's API, as one API token. A call on an organization names it by its slug, sends
    Sentry's JSON as it is, and returns Sentry's answer. A list call returns the items of each
    page of the list, in order. ``list_new_issues`` reads each organization that the token
    reaches, and returns a position and the fields of each new issue."""

    name = "Sentry"
    error = SentryError
    calls = ("list_new_issues",)

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/0"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        try:
            return response.json()["detail"]
        except (KeyError, TypeError):
            # Sentry refuses a field of a write under the name of the field, as in
            # {"status": [...]}, and some requests with a list of messages.
            return response.text

    async def list_results(self, path: str, params: dict | None = None) -> list[dict]:
        """The items of each page of the list at ``path``, in order. The ``Link`` header of a
        page names the cursor of the next page, and says whether that page holds results. A
        page with no ``Link`` header is the last."""
        response = await self.send("GET", path, params=params)
        results = response.json()
        # Sentry answers the issues of an organization with no project with no Link header.
        while response.links.get("next", {}).get("results") == "true":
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

    async def list_new_issues(
        self, position: dict | None, *, project: str | None = None
    ) -> tuple[dict, list[dict]]:
        """The issues that Sentry first saw after ``position``, oldest first, and the position
        after them. The issues are of each project that the token reaches, or of each project
        with the slug ``project``. A poll gives at most ``ISSUES_PER_POLL`` issues, and the
        rest come with the next position. Without a position, the position of now and no
        issue.

        Sentry can list an issue after a poll with a first seen time before the newest issue
        that the call gave. So the position holds ``since``, where the next search starts:
        ``LOOKBACK`` before the newest issue that the call gave, and never before the first
        poll. With ``project``, the newest issue of another project counts too when no issue
        waits for the next poll, so that the issues of the other projects do not pile up in
        the search. It also holds ``sent_issues``, the ID of each issue that the call gave and
        that the search of the poll found, so that no search gives an issue twice."""
        if not position:
            return {"since": datetime.now(UTC).isoformat(), "sent_issues": []}, []
        # The query replaces Sentry's default is:unresolved, so a resolved issue is new too.
        # Sentry reads a search with no project as the projects of the teams of the person who
        # made a personal token, and project -1 as each project that the token reaches.
        search = {"query": f"firstSeen:>={position['since']}", "sort": "new", "project": -1}
        # A new event does not move an issue in the order of first seen, so no issue moves
        # between the pages that a poll reads.
        issues = {
            issue["id"]: issue
            for organization in await self.list_results("/organizations/")
            for issue in await self.list_issues(organization["slug"], search)
        }
        found = sorted(
            issues.values(), key=lambda issue: datetime.fromisoformat(issue["firstSeen"])
        )
        new_issues = [
            issue
            for issue in found
            if issue["id"] not in position["sent_issues"]
            and (not project or issue["project"]["slug"] == project)
        ]
        sent, waiting = new_issues[:ISSUES_PER_POLL], new_issues[ISSUES_PER_POLL:]
        since = datetime.fromisoformat(position["since"])
        if found:
            reached = sent[-1] if waiting else found[-1]
            since = max(since, datetime.fromisoformat(reached["firstSeen"]) - LOOKBACK)
        # The search reads the first seen time that Sentry keeps for an issue. Sentry lists as
        # firstSeen the time of its earliest event, which an event that comes late with an
        # older time makes earlier. So a sent issue stays while the search finds it.
        sent_ids = {*position["sent_issues"], *(issue["id"] for issue in sent)}
        position = {
            "since": since.isoformat(),
            "sent_issues": [issue["id"] for issue in found if issue["id"] in sent_ids],
        }
        return position, [
            {
                "issue_id": issue["id"],
                "short_id": issue["shortId"],
                "title": issue["title"],
                "culprit": issue["culprit"],
                "level": issue["level"],
                "project": issue["project"]["slug"],
                "url": issue["permalink"],
                "first_seen": issue["firstSeen"],
            }
            for issue in sent
        ]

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
