from itertools import count
from urllib.parse import quote

import httpx

from .exceptions import ClickupError


class ClickupClient:
    """ClickUp's API v2, as one personal API token. Each call sends ClickUp's JSON as it is,
    and returns ClickUp's answer. ``list_tasks`` returns the tasks of each page, in order."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/v2"
        # ClickUp takes a personal token as it is, with no scheme such as Bearer.
        self.headers = {"Authorization": api_key}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            error = response.json()
            message = f"{error['ECODE']}: {error['err']}"
        except (ValueError, KeyError):
            # A proxy in front of ClickUp answers some failures with no JSON.
            message = response.reason_phrase
        raise ClickupError(
            f"ClickUp answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_workspaces(self) -> list[dict]:
        """The workspaces of the person of the token: ``GET /api/v2/team``. ClickUp's API v2
        calls a workspace a team."""
        answer = await self.request("GET", "/team")
        return answer["teams"]

    async def list_spaces(self, workspace_id: str) -> list[dict]:
        """``GET /api/v2/team/{workspace_id}/space``"""
        answer = await self.request("GET", f"/team/{quote(workspace_id, safe='')}/space")
        return answer["spaces"]

    async def list_folders(self, space_id: str) -> list[dict]:
        """``GET /api/v2/space/{space_id}/folder``"""
        answer = await self.request("GET", f"/space/{quote(space_id, safe='')}/folder")
        return answer["folders"]

    async def list_lists(self, folder_id: str) -> list[dict]:
        """The lists of the folder ``folder_id``: ``GET /api/v2/folder/{folder_id}/list``."""
        answer = await self.request("GET", f"/folder/{quote(folder_id, safe='')}/list")
        return answer["lists"]

    async def list_folderless_lists(self, space_id: str) -> list[dict]:
        """The lists of the space ``space_id`` that are in no folder:
        ``GET /api/v2/space/{space_id}/list``."""
        answer = await self.request("GET", f"/space/{quote(space_id, safe='')}/list")
        return answer["lists"]

    async def get_list(self, list_id: str) -> dict:
        """The list ``list_id`` with its ``statuses``, the names that the ``status`` of a task
        takes: ``GET /api/v2/list/{list_id}``."""
        return await self.request("GET", f"/list/{quote(list_id, safe='')}")

    async def list_custom_fields(self, list_id: str) -> list[dict]:
        """The custom fields of the list ``list_id`` that the token reaches, each with its ``id``
        and its ``type``: ``GET /api/v2/list/{list_id}/field``."""
        answer = await self.request("GET", f"/list/{quote(list_id, safe='')}/field")
        return answer["fields"]

    async def list_tasks(self, list_id: str, params: dict | None = None) -> list[dict]:
        """The tasks of the list ``list_id`` that ``params`` finds, from each page:
        ``GET /api/v2/list/{list_id}/task``. ``params`` are ClickUp's query parameters, such as
        ``{"statuses[]": ["to do", "in progress"]}``, and the client sets ``page``. ClickUp
        leaves out closed tasks unless ``include_closed`` is true, and gives only the tasks whose
        home list is ``list_id``."""
        path = f"/list/{quote(list_id, safe='')}/task"
        tasks = []
        for number in count():
            page = await self.request("GET", path, params={**(params or {}), "page": number})
            tasks += page["tasks"]
            if page["last_page"]:
                return tasks

    async def get_task(self, task_id: str) -> dict:
        """``GET /api/v2/task/{task_id}``"""
        return await self.request("GET", f"/task/{quote(task_id, safe='')}")

    async def create_task(self, list_id: str, body: dict) -> dict:
        """Make a task in the list ``list_id``: ``POST /api/v2/list/{list_id}/task``. ``body``
        can set custom fields in ``custom_fields``. ClickUp takes no idempotency key, so a create
        that runs again makes a second task."""
        return await self.request("POST", f"/list/{quote(list_id, safe='')}/task", json=body)

    async def update_task(self, task_id: str, body: dict) -> dict:
        """Change the fields that ``body`` names, such as ``status``:
        ``PUT /api/v2/task/{task_id}``. ClickUp changes no custom field here. Set each one with
        ``set_custom_field_value``."""
        return await self.request("PUT", f"/task/{quote(task_id, safe='')}", json=body)

    async def set_custom_field_value(self, task_id: str, field_id: str, body: dict) -> dict:
        """Set the custom field ``field_id`` of the task ``task_id`` to the ``value`` of
        ``body``: ``POST /api/v2/task/{task_id}/field/{field_id}``."""
        path = f"/task/{quote(task_id, safe='')}/field/{quote(field_id, safe='')}"
        return await self.request("POST", path, json=body)

    async def create_task_comment(self, task_id: str, body: dict) -> dict:
        """``POST /api/v2/task/{task_id}/comment``. ClickUp takes no idempotency key, so a
        comment that runs again adds a second comment."""
        return await self.request("POST", f"/task/{quote(task_id, safe='')}/comment", json=body)
