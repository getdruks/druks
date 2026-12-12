import json
from urllib.parse import quote
from uuid import uuid4

from druks.services.google import GoogleClient

# Each call that takes it says that the client works on files in shared drives too. Without
# it, Google answers as if no shared drive held the file.
ALL_DRIVES = {"supportsAllDrives": True}


def file_path(file_id: str) -> str:
    """The path of the file ``file_id``."""
    return f"/drive/v3/files/{quote(file_id, safe='')}"


class GoogleDriveClient(GoogleClient):
    """The file calls of the Google Drive API, in My Drive and in shared drives. Each sends
    Google's JSON as it is, and returns Google's answer or the content of a file."""

    async def list_files(self, params: dict | None = None) -> list[dict]:
        """The files of each page of the list that ``params``, Google's query parameters,
        select, such as ``{"q": "'<folder-id>' in parents"}``."""
        params = {**(params or {}), **ALL_DRIVES}
        if "fields" in params and "nextPageToken" not in params["fields"]:
            # An answer holds only the fields that ``fields`` names, and the list reads the
            # token of the next page.
            params["fields"] = f"nextPageToken, {params['fields']}"
        page = await self.request("GET", "/drive/v3/files", params=params)
        files = page["files"]
        while "nextPageToken" in page:
            params = {**params, "pageToken": page["nextPageToken"]}
            page = await self.request("GET", "/drive/v3/files", params=params)
            files += page["files"]
        return files

    async def get_file(self, file_id: str, params: dict | None = None) -> dict:
        """The metadata of the file ``file_id``. ``params`` are Google's query parameters,
        such as ``{"fields": "id, name, size"}``."""
        return await self.request(
            "GET", file_path(file_id), params={**(params or {}), **ALL_DRIVES}
        )

    async def download_file(self, file_id: str) -> bytes:
        """The content of the file ``file_id``. A Google Docs, Sheets, or Slides file has no
        content to download: export it."""
        response = await self.send("GET", file_path(file_id), params={"alt": "media", **ALL_DRIVES})
        return response.content

    async def export_file(self, file_id: str, mime_type: str) -> bytes:
        """The content of the Google Docs, Sheets, or Slides file ``file_id`` in the format
        ``mime_type``, such as ``application/pdf``. Google exports at most 10 MB."""
        response = await self.send(
            "GET", f"{file_path(file_id)}/export", params={"mimeType": mime_type}
        )
        return response.content

    async def upload_file(self, metadata: dict, content: bytes, mime_type: str) -> dict:
        """Make the file that ``metadata`` describes, with ``content`` of the type
        ``mime_type``, in one request of at most 5 MB. An upload that runs again makes a
        second file."""
        boundary = uuid4().hex
        body = b"".join(
            [
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
                json.dumps(metadata).encode(),
                f"\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode(),
                content,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        return await self.request(
            "POST",
            "/upload/drive/v3/files",
            params={"uploadType": "multipart", **ALL_DRIVES},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            content=body,
        )
