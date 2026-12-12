from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
REPORT = {"id": "file-1", "name": "report.csv", "mimeType": "text/csv"}
SUMMARY = {"id": "file-2", "name": "summary.csv", "mimeType": "text/csv"}


@pytest.fixture
def google_drive(declared_services):
    # No app of the suite uses the service, so only these tests declare it.
    return import_module("druks.services.google_drive").GoogleDrive


async def test_each_call_sends_google_its_request_with_the_token_of_the_sign_in(
    monkeypatch, google_drive
):
    content = b"a,b\r\n1,2\r\n"
    pdf = b"%PDF-1.7\n"
    answers = [
        httpx.Response(200, json={"files": [REPORT], "nextPageToken": "page-2"}),
        httpx.Response(200, json={"files": [SUMMARY]}),
        httpx.Response(200, json=REPORT),
        httpx.Response(200, content=content),
        httpx.Response(200, content=pdf),
        httpx.Response(200, json=SUMMARY),
    ]
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return answers.pop(0)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-google"))
    connection = Connection(google_drive, SimpleNamespace(id="sign-in-1"))
    drive = await google_drive.get_client(connection)
    shared_drive = {
        "corpora": "drive",
        "driveId": "drive-1",
        "includeItemsFromAllDrives": True,
        "fields": "files(id, name, mimeType)",
    }
    metadata = {"name": "summary.csv", "parents": ["folder-1"]}

    assert await drive.list_files(shared_drive) == [REPORT, SUMMARY]
    assert await drive.get_file("file-1", {"fields": "id, name"}) == REPORT
    assert await drive.download_file("file-1") == content
    assert await drive.export_file("doc-1", "application/pdf") == pdf
    assert await drive.upload_file(metadata, content, "text/csv") == SUMMARY

    # The list asks for the token of the next page, and sends each page the same query.
    listed = {
        **shared_drive,
        "fields": "nextPageToken, files(id, name, mimeType)",
        "supportsAllDrives": True,
    }
    all_drives = {"supportsAllDrives": True}
    assert [(request.method, request.url) for request in requests] == [
        ("GET", httpx.URL(FILES, params=listed)),
        ("GET", httpx.URL(FILES, params={**listed, "pageToken": "page-2"})),
        ("GET", httpx.URL(f"{FILES}/file-1", params={"fields": "id, name", **all_drives})),
        ("GET", httpx.URL(f"{FILES}/file-1", params={"alt": "media", **all_drives})),
        ("GET", httpx.URL(f"{FILES}/doc-1/export", params={"mimeType": "application/pdf"})),
        ("POST", httpx.URL(UPLOAD, params={"uploadType": "multipart", **all_drives})),
    ]
    assert {request.headers["Authorization"] for request in requests} == {"Bearer at-google"}
    uploaded = requests[-1]
    boundary = uploaded.headers["Content-Type"].removeprefix("multipart/related; boundary=")
    assert uploaded.content.decode() == (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        '{"name": "summary.csv", "parents": ["folder-1"]}'
        f"\r\n--{boundary}\r\nContent-Type: text/csv\r\n\r\n"
        "a,b\r\n1,2\r\n"
        f"\r\n--{boundary}--\r\n"
    )
