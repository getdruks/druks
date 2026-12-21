import json
from collections.abc import AsyncIterator
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from uuid import uuid4

from druks.files import File
from druks.services.google import GoogleClient, GoogleError

# Each call that takes it says that the client works on files in shared drives too. Without
# it, Google answers as if no shared drive held the file.
ALL_DRIVES = {"supportsAllDrives": True}
FOLDER = "application/vnd.google-apps.folder"
# Without fields, the file of a change holds only its ID, name and type.
NEW_FILE_FIELDS = (
    "changes(time, file(id, name, mimeType, parents, owners(emailAddress), webViewLink, "
    "createdTime, trashed))"
)
# The largest page of Drive, so that a call reads past many edits with one request.
CHANGES_A_CALL = 1000
NEW_FILES_A_CALL = 50


def file_path(file_id: str) -> str:
    """The path of the file ``file_id``."""
    return f"/drive/v3/files/{quote(file_id, safe='')}"


class GoogleDriveClient(GoogleClient):
    """The file calls of the Google Drive API, in My Drive and in shared drives, and the calls
    that follow the changes in the Drive of one person. A file call sends Google's JSON as it
    is, and returns Google's answer or the content of a file. The step calls give the
    metadata as plain values or a ``File``."""

    calls = ("list_changes", "list_new_files", "get_file_metadata", "get_file_content")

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

    async def get_file_metadata(self, file_id: str) -> dict:
        """Give the size in bytes and the MD5 checksum when Drive has them."""
        metadata = await self.get_file(
            file_id, {"fields": "name, mimeType, size, md5Checksum, modifiedTime, trashed"}
        )
        return {
            "name": metadata["name"],
            "mime_type": metadata["mimeType"],
            "size": int(metadata["size"]) if "size" in metadata else None,
            "checksum": metadata.get("md5Checksum"),
            "modified_at": metadata["modifiedTime"],
            "is_trashed": metadata["trashed"],
        }

    async def get_file_content(self, file_id: str) -> File:
        """Give the file with its name, content type and a stream of its content."""
        metadata = await self.get_file(file_id, {"fields": "name, mimeType"})

        if metadata["mimeType"].startswith("application/vnd.google-apps."):
            raise GoogleError(
                f"'{metadata['name']}' in Google Drive has no content to download. "
                "Choose an uploaded file or export the document first."
            )

        async def content() -> AsyncIterator[bytes]:
            params = {"alt": "media", **ALL_DRIVES}
            async with self.stream("GET", file_path(file_id), params=params) as response:
                async for chunk in response.aiter_bytes():
                    yield chunk

        return File(name=metadata["name"], content_type=metadata["mimeType"], content=content())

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

    async def list_changes(
        self, position: str | None, *, params: dict | None = None, limit: int = 50
    ) -> tuple[str, list[dict]]:
        """The position to go on from, and the changes of the files that the person can see
        since ``position``, oldest first. A position is a page token of Drive. ``params`` are
        Google's query parameters, such as ``{"fields": "changes(fileId, time)"}``. The call
        asks for pages that hold at most the rest of ``limit``, so it returns at most
        ``limit`` changes, and the position starts the next page. Fewer changes than
        ``limit`` mean that the call read each change up to now."""
        if not position:
            page_token, _ = await self._get_start_page_token()
            return page_token, []
        params = {**(params or {}), **ALL_DRIVES}
        for token in ("newStartPageToken", "nextPageToken"):
            # An answer holds only the fields that ``fields`` names, and the call reads both
            # tokens.
            if "fields" in params and token not in params["fields"]:
                params["fields"] = f"{token}, {params['fields']}"
        changes = []
        page_token = position
        while len(changes) < limit:
            query = {**params, "pageToken": page_token, "pageSize": limit - len(changes)}
            page = await self.request("GET", "/drive/v3/changes", params=query)
            changes += page["changes"]
            if "newStartPageToken" in page:
                return page["newStartPageToken"], changes
            page_token = page["nextPageToken"]
        return page_token, changes

    async def list_new_files(
        self, position: dict | None, *, folder: str | None = None
    ) -> tuple[dict, list[dict]]:
        """The position to go on from, and the files that Drive created after the position,
        in the order of their last change. With ``folder``, the name or the ID of a folder,
        only the files in that folder count. A folder, a file in the trash and a removed file
        never count. A call gives each file once, and at most 50 files. The next call gives
        the rest. Without a position, when the person has no such folder, or when Drive
        refuses the changes with HTTP 410, the call returns the position of now and no file.

        The position holds Drive's page token, ``created_after``, and the files that the call
        gave since that time. ``created_after`` goes on to the time of the last change only
        when a call read each change up to now: Drive lists the changes oldest first, so
        such a call saw each file that Drive created up to that time."""
        folder_id = await self.get_folder_id(folder) if position and folder else None
        if not position or (folder and not folder_id):
            page_token, now = await self._get_start_page_token()
            return {
                "page_token": page_token,
                # Google dates its answer to the second, and a file of that second can be
                # older than the page token. Drive dates a file to the millisecond, so the
                # last millisecond of that second is the start.
                "created_after": now.replace(microsecond=999000).isoformat(),
                "delivered_files": {},
            }, []
        try:
            page_token, changes = await self.list_changes(
                position["page_token"], params={"fields": NEW_FILE_FIELDS}, limit=CHANGES_A_CALL
            )
        except GoogleError as error:
            # Drive's reference names no status for a position that Drive no longer has. 410
            # says that a thing is gone for good, so the call goes on from now.
            if error.status_code == 410:
                return await self.list_new_files(None)
            raise
        created_after = datetime.fromisoformat(position["created_after"])
        # A failed poll runs again with the same position, so the call leaves it as it is.
        delivered_files = dict(position["delivered_files"])
        files = []
        for change in changes:
            # A removal holds no file.
            file = change.get("file")
            if (
                file
                and not file["trashed"]
                and file["mimeType"] != FOLDER
                and datetime.fromisoformat(file["createdTime"]) > created_after
                and file["id"] not in delivered_files
                and (not folder_id or folder_id in file.get("parents", []))
            ):
                if len(files) == NEW_FILES_A_CALL:
                    # The next call reads these changes again, and skips the files that it gave.
                    return {**position, "delivered_files": delivered_files}, files
                delivered_files[file["id"]] = file["createdTime"]
                files.append(
                    {
                        "file_id": file["id"],
                        "name": file["name"],
                        "mime_type": file["mimeType"],
                        "folder_id": file.get("parents", [None])[0],
                        "owner": file.get("owners", [{}])[0].get("emailAddress"),
                        "url": file["webViewLink"],
                    }
                )
        # The limit can stop a call exactly where the changes of Drive end, so a call that reads
        # as many changes as it may asks Drive for one more.
        has_read_each_change = (
            len(changes) < CHANGES_A_CALL or not (await self.list_changes(page_token, limit=1))[1]
        )
        if changes and has_read_each_change:
            created_after = max(created_after, datetime.fromisoformat(changes[-1]["time"]))
            delivered_files = {
                file_id: created_time
                for file_id, created_time in delivered_files.items()
                if datetime.fromisoformat(created_time) > created_after
            }
        return {
            "page_token": page_token,
            "created_after": created_after.isoformat(),
            "delivered_files": delivered_files,
        }, files

    async def get_folder_id(self, folder: str) -> str | None:
        """Drive's ID of the folder that the person can see under the name or the ID
        ``folder``, or None when the person has no such folder. A name that several folders
        have raises GoogleError, because the call cannot tell which folder it means."""
        folders = await self.list_files(
            {
                "q": f"mimeType = '{FOLDER}' and trashed = false",
                "fields": "files(id, name)",
                "pageSize": 1000,
            }
        )
        folder_ids = [each["id"] for each in folders if folder in (each["id"], each["name"])]
        if len(folder_ids) > 1:
            raise GoogleError(
                f"{len(folder_ids)} folders in Google Drive have the name '{folder}'. Give the "
                "ID of the folder."
            )
        if folder_ids:
            return folder_ids[0]

    async def _get_start_page_token(self) -> tuple[str, datetime]:
        """Drive's page token of now, and the time of Google's answer, to the second. Google
        gives the time of each change and of each file with the same clock."""
        response = await self.send("GET", "/drive/v3/changes/startPageToken", params=ALL_DRIVES)
        return response.json()["startPageToken"], parsedate_to_datetime(response.headers["Date"])
