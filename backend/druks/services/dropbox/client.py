import json

import httpx

from .exceptions import DropboxError

API = "https://api.dropboxapi.com/2"
CONTENT = "https://content.dropboxapi.com/2"


def get_api_arg(argument: dict) -> str:
    # An HTTP header carries no U+007F and no character after it. json.dumps escapes each of
    # them but U+007F.
    return json.dumps(argument).replace("\x7f", "\\u007f")


class DropboxClient:
    """The Dropbox API, as one sign-in. Each call is one POST, to api.dropboxapi.com, or to
    content.dropboxapi.com for the content of a file."""

    def __init__(self, access_token: str) -> None:
        self.headers = {"Authorization": f"Bearer {access_token}"}

    async def request(self, url: str, **values) -> httpx.Response:
        # The code of an app can give the URL, and the token goes only to Dropbox.
        if not url.startswith((f"{API}/", f"{CONTENT}/")):
            raise DropboxError(f"The URL {url} does not lead to {API} or {CONTENT}")
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.post(url, **values)
        if response.is_success:
            return response
        try:
            error = response.json()
            summary = error["error_summary"]
        except (ValueError, KeyError):
            # Dropbox answers a bad request with a line of plain text.
            error, summary = {}, response.text or response.reason_phrase
        if summary.startswith("missing_scope/"):
            summary = f"the token lacks the scope {error['error']['required_scope']}"
        raise DropboxError(
            f"Dropbox answered POST {url} with HTTP {response.status_code}: {summary}"
        )

    async def call(self, route: str, arguments: dict | None = None) -> dict:
        return (await self.request(f"{API}/{route}", json=arguments)).json()

    async def list_folder(self, path: str) -> list[dict]:
        page = await self.call("files/list_folder", {"path": path})
        entries = page["entries"]
        while page["has_more"]:
            page = await self.call("files/list_folder/continue", {"cursor": page["cursor"]})
            entries += page["entries"]
        return entries

    async def get_metadata(self, path: str) -> dict:
        return await self.call("files/get_metadata", {"path": path})

    async def download(self, path: str) -> tuple[dict, bytes]:
        response = await self.request(
            f"{CONTENT}/files/download", headers={"Dropbox-API-Arg": get_api_arg({"path": path})}
        )
        return json.loads(response.headers["Dropbox-API-Result"]), response.content

    async def upload(self, path: str, content: bytes, mode: str | dict = "add") -> dict:
        argument = {"path": path, "mode": mode, "autorename": False}
        response = await self.request(
            f"{CONTENT}/files/upload",
            headers={
                "Dropbox-API-Arg": get_api_arg(argument),
                "Content-Type": "application/octet-stream",
            },
            content=content,
        )
        return response.json()
