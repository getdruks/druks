from urllib.parse import quote

import httpx

from .exceptions import AsanaError

# The most objects that Asana gives in one page of a list.
PAGE_SIZE = 100


class AsanaClient:
    """Asana's API, as one personal access token. Each call sends Asana's JSON as it is, and
    returns Asana's answer. A list call returns the objects of each page of the list, in
    order."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/1.0"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            message = "; ".join(error["message"] for error in response.json()["errors"])
        except (ValueError, KeyError):
            # A proxy in front of Asana answers some failures with no JSON.
            message = response.reason_phrase
        raise AsanaError(
            f"Asana answered {method} {self.url}{path} with HTTP {response.status_code}: {message}"
        )

    async def list_results(self, path: str, params: dict | None = None) -> list[dict]:
        """The objects of each page of the list at ``path``, in order. Without a ``limit``,
        Asana cuts a long list at about 1,000 objects, so the client asks for pages. It sends
        the ``offset`` of ``next_page`` and not its ``uri``, so the token goes only to the host
        of the card."""
        params = {**(params or {}), "limit": PAGE_SIZE}
        page = await self.request("GET", path, params=params)
        results = page["data"]
        while page["next_page"]:
            params = {**params, "offset": page["next_page"]["offset"]}
            page = await self.request("GET", path, params=params)
            results += page["data"]
        return results

    async def list_workspaces(self) -> list[dict]:
        """The workspaces and the organizations of the user of the token:
        ``GET /workspaces``."""
        return await self.list_results("/workspaces")

    async def list_projects(self, workspace_gid: str, params: dict | None = None) -> list[dict]:
        """The projects of the workspace ``workspace_gid``:
        ``GET /workspaces/{workspace_gid}/projects``. ``params`` are Asana's query parameters,
        such as ``{"archived": False, "opt_fields": "name,team.name"}``."""
        return await self.list_results(
            f"/workspaces/{quote(workspace_gid, safe='')}/projects", params
        )

    async def list_tasks(self, project_gid: str, params: dict | None = None) -> list[dict]:
        """The tasks of the project ``project_gid``: ``GET /projects/{project_gid}/tasks``.
        ``params`` are Asana's query parameters, such as
        ``{"completed_since": "now", "opt_fields": "name,assignee.name,custom_fields"}``."""
        return await self.list_results(f"/projects/{quote(project_gid, safe='')}/tasks", params)

    async def create_task(self, body: dict) -> dict:
        """Make the task that the ``data`` of ``body`` holds: ``POST /tasks``. A create that
        runs again makes a second task."""
        return await self.request("POST", "/tasks", json=body)

    async def update_task(self, task_gid: str, body: dict) -> dict:
        """Change the fields that the ``data`` of ``body`` names on the task, and return the
        task: ``PUT /tasks/{task_gid}``."""
        return await self.request("PUT", f"/tasks/{quote(task_gid, safe='')}", json=body)

    async def create_comment(self, task_gid: str, body: dict) -> dict:
        """Add the comment that the ``data`` of ``body`` holds to the task, as the user of the
        token, and return it: ``POST /tasks/{task_gid}/stories``. Asana calls a comment a
        story. A comment that runs again adds a second comment."""
        return await self.request("POST", f"/tasks/{quote(task_gid, safe='')}/stories", json=body)
