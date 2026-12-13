import re
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import NeonError

# The most branches that Neon gives in one page of a list.
PAGE_SIZE = 10000
# The fields of Neon's answer to a create that hold the password of a Postgres role.
PASSWORD_FIELDS = ("connection_uris", "roles")


class NeonClient(ServiceClient):
    """The Neon API, on one project, as one API key. Each call goes to the project, sends
    Neon's JSON as it is, and returns Neon's answer. A call names a branch by its id, such as
    ``br-wispy-dew-591433``."""

    name = "Neon"
    error = NeonError

    def __init__(self, host: str, api_key: str, project_id: str) -> None:
        self.url = f"https://{host}/api/v2/projects/{quote(project_id, safe='')}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["message"]

    async def get_project(self) -> dict:
        """The project, with its name and its owner: ``GET /projects/{project_id}``."""
        return (await self.request("GET", ""))["project"]

    async def list_branches(self, params: dict | None = None) -> list[dict]:
        """The branches of the project that ``params``, Neon's query parameters, find, such as
        ``{"search": "preview/"}``: ``GET /projects/{project_id}/branches``. The client reads
        each page with the cursor that the page before names."""
        params = {**(params or {}), "limit": PAGE_SIZE}
        page = await self.request("GET", "/branches", params=params)
        branches = page["branches"]
        while cursor := page.get("pagination", {}).get("next"):
            page = await self.request("GET", "/branches", params={**params, "cursor": cursor})
            branches += page["branches"]
        return branches

    async def create_branch(self, body: dict | None = None) -> dict:
        """Make a branch: ``POST /projects/{project_id}/branches``. ``branch`` in ``body``
        holds Neon's fields of the branch, such as its ``name`` and its ``parent_id``. Without
        a ``parent_id``, Neon makes the branch from the default branch of the project. Unless
        ``body`` names its ``endpoints``, the branch gets one ``read_write`` compute, which an
        app connects to. The answer holds the branch, its computes, its databases, and the
        ``operations`` that make it. Neon documents no idempotency key, so a create that runs
        again makes a second branch."""
        answer = await self.request(
            "POST", "/branches", json={"endpoints": [{"type": "read_write"}], **(body or {})}
        )
        # Druks records what a step returns, and a step can return this answer, so the answer
        # keeps no password. An app reads the URI with get_connection_uri where it connects.
        return {name: value for name, value in answer.items() if name not in PASSWORD_FIELDS}

    async def get_operation(self, operation_id: str) -> dict:
        """The operation ``operation_id``, with its ``status``:
        ``GET /projects/{project_id}/operations/{operation_id}``. ``finished`` and ``skipped``
        end an operation that worked. ``failed``, ``error`` and ``cancelled`` end one that did
        not."""
        path = f"/operations/{quote(operation_id, safe='')}"
        return (await self.request("GET", path))["operation"]

    async def get_connection_uri(
        self, branch_id: str, *, database_name: str, role_name: str, pooled: bool = False
    ) -> str:
        """The Postgres connection URI of the database ``database_name`` of the branch
        ``branch_id``, as the role ``role_name``: ``GET /projects/{project_id}/connection_uri``.
        With ``pooled``, the URI goes through Neon's connection pooler. The URI holds the
        password of the role."""
        answer = await self.request(
            "GET",
            "/connection_uri",
            params={
                "branch_id": branch_id,
                "database_name": database_name,
                "role_name": role_name,
                "pooled": pooled,
            },
        )
        return answer["uri"]

    async def delete_branch(self, branch_id: str) -> dict:
        """Delete the branch ``branch_id`` with its databases, its roles and its computes, and
        return Neon's answer, which holds the ``operations`` of the delete:
        ``DELETE /projects/{project_id}/branches/{branch_id}``. Neon refuses to delete the
        default branch, a protected branch, and a branch that has child branches. Neon answers
        a delete of a branch that it already deleted with no body, so the call returns an empty
        dict, and a delete that runs again does nothing."""
        if not re.fullmatch(r"br-[a-z0-9-]{1,57}", branch_id):
            raise NeonError("Invalid Neon branch ID. Use the ID from list_branches().")
        return await self.request("DELETE", f"/branches/{branch_id}")
