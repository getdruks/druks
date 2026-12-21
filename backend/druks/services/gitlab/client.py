import json
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import GitlabError

# The most objects that GitLab gives in one page of a list.
PAGE_SIZE = 100


def project_path(project: int | str, *parts: int | str) -> str:
    """The API path of ``parts`` in the project ``project``, with each part quoted, so that no
    value reaches another path of GitLab. ``project`` is the ID of the project or its full
    path, such as ``acme/web``, which GitLab takes URL-encoded."""
    return "/projects/" + "/".join(quote(str(part), safe="") for part in (project, *parts))


class GitlabClient(ServiceClient):
    """The GitLab.com REST API, as one access token. Each call sends GitLab's JSON as it
    is, and returns GitLab's answer. A list call returns the objects of each page of the list,
    in order."""

    name = "GitLab"
    error = GitlabError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/v4"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if "error" in error:
            # GitLab refuses a parameter with an error only, such as "title is missing", and a
            # token that lacks a scope with an error and its description.
            description = error.get("error_description")
            return f"{error['error']}: {description}" if description else error["error"]
        # A message is a text, or the messages of each refused field under its name.
        message = error["message"]
        return message if isinstance(message, str) else json.dumps(message)

    async def list_results(self, path: str, params: dict | None = None) -> list[dict]:
        """Read only the page number from a next link. Keep the host, path and filters."""
        params = {**(params or {}), "per_page": PAGE_SIZE}
        results = []
        while True:
            response = await self.send("GET", path, params=params)
            results.extend(response.json())
            page = response.headers.get("x-next-page")
            if not page and (link := response.links.get("next")):
                page = httpx.URL(link["url"]).params.get("page")
            if not page:
                return results
            params["page"] = page

    async def list_issues(self, project: int | str, params: dict | None = None) -> list[dict]:
        """The issues of the project: ``GET /projects/{id}/issues``. ``params`` are GitLab's
        query parameters, such as ``{"state": "opened", "labels": "bug"}``."""
        return await self.list_results(project_path(project, "issues"), params)

    async def get_issue(self, project: int | str, issue_iid: int) -> dict:
        """The issue ``issue_iid``, the number of the issue in the project:
        ``GET /projects/{id}/issues/{issue_iid}``."""
        return await self.request("GET", project_path(project, "issues", issue_iid))

    async def create_issue(self, project: int | str, body: dict) -> dict:
        """Make the issue that ``body`` holds in the project, such as ``{"title": "Fix the
        login", "labels": "bug"}``, and return it: ``POST /projects/{id}/issues``. A create
        that runs again makes a second issue."""
        return await self.request("POST", project_path(project, "issues"), json=body)

    async def create_issue_note(self, project: int | str, issue_iid: int, body: dict) -> dict:
        """Add the note that ``body`` holds, such as ``{"body": "The fix is in !16."}``, to the
        issue ``issue_iid`` as the user of the token, and return it:
        ``POST /projects/{id}/issues/{issue_iid}/notes``. A note that runs again adds a second
        note."""
        path = project_path(project, "issues", issue_iid, "notes")
        return await self.request("POST", path, json=body)

    async def list_merge_requests(
        self, project: int | str, params: dict | None = None
    ) -> list[dict]:
        """The merge requests of the project: ``GET /projects/{id}/merge_requests``. ``params``
        are GitLab's query parameters, such as
        ``{"state": "opened", "target_branch": "main"}``."""
        return await self.list_results(project_path(project, "merge_requests"), params)

    async def get_merge_request(self, project: int | str, merge_request_iid: int) -> dict:
        """The merge request ``merge_request_iid``, the number of the merge request in the
        project, with the pipeline of its last commit in ``head_pipeline``:
        ``GET /projects/{id}/merge_requests/{merge_request_iid}``."""
        path = project_path(project, "merge_requests", merge_request_iid)
        return await self.request("GET", path)

    async def create_merge_request_note(
        self, project: int | str, merge_request_iid: int, body: dict
    ) -> dict:
        """Add the note that ``body`` holds to the merge request ``merge_request_iid`` as the
        user of the token, and return it:
        ``POST /projects/{id}/merge_requests/{merge_request_iid}/notes``. A note that runs
        again adds a second note."""
        path = project_path(project, "merge_requests", merge_request_iid, "notes")
        return await self.request("POST", path, json=body)

    async def list_pipelines(self, project: int | str, params: dict | None = None) -> list[dict]:
        """The pipelines of the project, each with its ``status``:
        ``GET /projects/{id}/pipelines``. ``params`` are GitLab's query parameters, such as
        ``{"ref": "main", "status": "failed"}``."""
        return await self.list_results(project_path(project, "pipelines"), params)

    async def get_pipeline(self, project: int | str, pipeline_id: int) -> dict:
        """The pipeline ``pipeline_id`` of the project, with its ``status``:
        ``GET /projects/{id}/pipelines/{pipeline_id}``."""
        return await self.request("GET", project_path(project, "pipelines", pipeline_id))

    async def download_tarball(self, project: int | str) -> bytes:
        """The gzipped tarball of the default branch of the project:
        ``GET /projects/{id}/repository/archive.tar.gz``."""
        response = await self.send("GET", project_path(project, "repository", "archive.tar.gz"))
        return response.content
