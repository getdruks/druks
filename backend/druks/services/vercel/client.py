from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import VercelError

REPOSITORY_FIELDS = (
    "type",
    "repoId",
    "repo",
    "org",
    "projectId",
    "projectName",
    "projectNamespace",
    "uuid",
    "slug",
    "owner",
    "productionBranch",
)


class VercelClient(ServiceClient):
    """Read projects and manage preview deployments with one team's access token."""

    name = "Vercel"
    error = VercelError
    # Vercel answers a token that it deleted, or that no longer reaches the team, with 403.
    stopped_statuses = (401, 403)

    def __init__(self, host: str, api_key: str, team_id: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.team_id = team_id

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        return f"{error['code']}: {error['message']}"

    async def list_items(self, path: str, key: str, params: dict) -> list[dict]:
        """The items under ``key`` of each page of the list at ``path``, in order. The client
        asks for the page that the ``next`` of ``pagination`` names, until ``next`` is null."""
        params = {**params, "teamId": self.team_id}
        page = await self.request("GET", path, params=params)
        items = page[key]
        while next_page := page["pagination"]["next"]:
            # Vercel names the next page with a continuation token, which ``from`` takes, or
            # with a timestamp, which ``until`` takes.
            cursor = "from" if isinstance(next_page, str) else "until"
            page = await self.request("GET", path, params={**params, cursor: next_page})
            items += page[key]
        return items

    async def list_projects(self, params: dict | None = None) -> list[dict]:
        """The ID, name and Git repository of each project on the team:
        ``GET /v10/projects``. ``params`` are Vercel's query parameters, such as
        ``{"search": "docs"}``."""
        projects = await self.list_items("/v10/projects", "projects", params or {})
        # A project can contain credentials, including deploy hooks inside its Git link.
        results = []
        for project in projects:
            result = {"id": project["id"], "name": project["name"]}
            if link := project.get("link"):
                result["link"] = {key: link[key] for key in REPOSITORY_FIELDS if key in link}
            results.append(result)
        return results

    async def list_deployments(self, project_id: str, params: dict | None = None) -> list[dict]:
        """The deployments of the project ``project_id``, its ID or its name:
        ``GET /v7/deployments``. ``params`` are Vercel's query parameters, such as
        ``{"state": "ERROR"}``, or ``{"meta-druksRun": run_id}`` for the deployments whose
        ``meta`` holds ``druksRun`` with that value."""
        params = {**(params or {}), "projectId": project_id}
        return await self.list_items("/v7/deployments", "deployments", params)

    async def get_deployment(self, deployment_id: str) -> dict:
        """The deployment ``deployment_id``, its ID or its URL, with its state in
        ``readyState``: ``GET /v13/deployments/{idOrUrl}``."""
        return await self.request(
            "GET",
            f"/v13/deployments/{quote(deployment_id, safe='')}",
            params={"teamId": self.team_id},
        )

    async def list_deployment_events(
        self, deployment_id: str, params: dict | None = None
    ) -> list[dict]:
        """The build events of the deployment ``deployment_id``, such as each line of its build
        log: ``GET /v3/deployments/{idOrUrl}/events``. Without a ``limit`` in ``params``, the
        client asks for each event that Vercel has."""
        return await self.request(
            "GET",
            f"/v3/deployments/{quote(deployment_id, safe='')}/events",
            params={"limit": -1, **(params or {}), "teamId": self.team_id},
        )

    async def create_preview_deployment(
        self, project_id: str, git_source: dict, *, meta: dict | None = None
    ) -> dict:
        """Make a preview deployment of the project ``project_id`` from ``git_source``, a commit
        of the Git repository of the project, and return it: ``POST /v13/deployments``. The
        client sends no ``target``, so Vercel makes a preview deployment and never a production
        one. Vercel keeps ``meta``, a dict of strings, on the deployment. Vercel takes no
        idempotency key, so a create that runs again can make a second deployment."""
        return await self.request(
            "POST",
            "/v13/deployments",
            params={"teamId": self.team_id},
            json={
                "name": project_id,
                "project": project_id,
                "gitSource": git_source,
                "meta": meta or {},
            },
        )

    async def cancel_deployment(self, deployment_id: str) -> dict:
        """Stop the build of the deployment ``deployment_id``, and return the deployment with
        ``readyState`` ``CANCELED``: ``PATCH /v12/deployments/{id}/cancel``. Vercel refuses a
        deployment that is ``READY``, ``ERROR`` or ``CANCELED`` with HTTP 400, so a cancel that
        runs again raises VercelError."""
        return await self.request(
            "PATCH",
            f"/v12/deployments/{quote(deployment_id, safe='')}/cancel",
            params={"teamId": self.team_id},
        )
