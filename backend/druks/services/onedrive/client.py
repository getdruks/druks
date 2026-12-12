from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


def item_path(path: str) -> str:
    """The Graph path of the item at ``path`` in the OneDrive of the person, such as
    ``/Reports/Q3 sales.csv``. The path ``""`` is the top folder."""
    if path:
        return f"/v1.0/me/drive/root:{quote(path, safe='/')}:"
    return "/v1.0/me/drive/root"


class OnedriveClient(MicrosoftClient):
    """The file calls of Microsoft Graph, in the OneDrive of the signed-in person. Each call
    names an item by its path. It sends Graph's JSON as it is, and returns Graph's answer."""

    async def list_children(self, path: str, params: dict | None = None) -> dict:
        """One page of the files and folders in the folder at ``path``. ``params`` are
        Graph's query parameters, such as ``{"$top": 50}``."""
        return await self.request("GET", f"{item_path(path)}/children", params=params)

    async def get_item(self, path: str) -> dict:
        return await self.request("GET", item_path(path))

    async def download(self, path: str) -> bytes:
        # Graph redirects to a preauthenticated URL on another host. httpx drops the token
        # on a redirect to another host, so the token goes to Graph only.
        response = await self.send("GET", f"{item_path(path)}/content", follow_redirects=True)
        return response.content

    async def upload(self, path: str, content: bytes, conflict_behavior: str = "replace") -> dict:
        """Write ``content`` to the file at ``path`` in one request, and return its metadata.
        ``conflict_behavior`` is what Graph does when a file is at ``path``: ``"replace"``,
        ``"fail"`` or ``"rename"``."""
        return await self.request(
            "PUT",
            f"{item_path(path)}/content",
            params={"@microsoft.graph.conflictBehavior": conflict_behavior},
            headers={"Content-Type": "application/octet-stream"},
            content=content,
        )
