import json
import threading
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import Connection
from druks.services.google import GoogleError

FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
REPORT = {"id": "file-1", "name": "report.csv", "mimeType": "text/csv"}
SUMMARY = {"id": "file-2", "name": "summary.csv", "mimeType": "text/csv"}
FOLDER = "application/vnd.google-apps.folder"
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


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


@pytest.fixture
async def drive_files(monkeypatch, google_drive):
    fake = SimpleNamespace(answers=[], requests=[])

    def handle(request):
        fake.requests.append(request)
        return fake.answers.pop(0)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-google"))
    connection = Connection(google_drive, SimpleNamespace(id="sign-in-1"))
    fake.client = await google_drive.get_client(connection)
    return fake


def test_steps_can_check_a_file_and_save_the_download_as_a_file(google_drive, tmp_path):
    service_registry.register(google_drive)
    path = tmp_path / "reports.yaml"
    path.write_text("""
apiVersion: druks/v1
kind: App
name: reports
records:
  - name: Report
    fields:
      - {name: file_id, type: text, key: true}
      - {name: owner, type: user}
      - {name: report, type: file}
workflows:
  - name: fetch_report
    record: Report
    runs: {onRecordAdd: true}
    inputs: [{name: owner}]
    steps:
      - name: check
        actor: owner
        access: [google_drive.read]
        call: google_drive.get_file_metadata
        with:
          file_id: "{{ record.file_id }}"
        outputs:
          - {name: checksum, type: text, optional: true}
      - name: fetch
        actor: owner
        access: [google_drive.read]
        call: google_drive.get_file_content
        with:
          file_id: "{{ record.file_id }}"
        outputs:
          - {name: report}
""")

    check_manifests([path])


async def test_get_file_metadata_gives_plain_values_for_a_file_in_the_trash(drive_files):
    metadata = {
        **REPORT,
        "size": "42",
        "md5Checksum": "abc123",
        "modifiedTime": "2026-12-18T10:00:00.000Z",
        "trashed": True,
    }
    drive_files.answers = [httpx.Response(200, json=metadata)]

    assert await drive_files.client.get_file_metadata("file-1") == {
        "name": "report.csv",
        "mime_type": "text/csv",
        "size": 42,
        "checksum": "abc123",
        "modified_at": "2026-12-18T10:00:00.000Z",
        "is_trashed": True,
    }
    [request] = drive_files.requests
    assert request.url.params["supportsAllDrives"] == "true"
    assert set(request.url.params["fields"].replace(" ", "").split(",")) == set(metadata) - {"id"}


async def test_get_file_content_gives_the_name_type_and_content_of_the_file(drive_files):
    content = b"a,b\r\n1,2\r\n"
    drive_files.answers = [httpx.Response(200, json=REPORT), httpx.Response(200, content=content)]

    file = await drive_files.client.get_file_content("file-1")

    assert file.name == "report.csv"
    assert file.content_type == "text/csv"
    assert b"".join([part async for part in file.stream()]) == content
    metadata, download = drive_files.requests
    assert metadata.url.path == download.url.path == "/drive/v3/files/file-1"
    assert download.url.params == httpx.QueryParams(alt="media", supportsAllDrives=True)
    assert {request.headers["Authorization"] for request in drive_files.requests} == {
        "Bearer at-google"
    }


async def test_get_file_content_refuses_a_native_google_document(drive_files):
    document = {"name": "Notes", "mimeType": "application/vnd.google-apps.document"}
    drive_files.answers = [httpx.Response(200, json=document)]

    with pytest.raises(GoogleError, match="Notes.*no content to download"):
        await drive_files.client.get_file_content("doc-1")


def drive_time(moment):
    """A time as Drive writes it, to the millisecond."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def refusal(status, message):
    return {"error": {"code": status, "message": message}}


class Drive:
    """The Drive of one person, as the changes of Drive's API show it. Drive keeps the last
    change of each file, in the order of the changes, and a change shows the file as it is
    now. A page token is the number of the first change of the page."""

    def __init__(self, page_size=100, step=timedelta(seconds=1)):
        self.clock = START
        self.step = step
        self.files = {}
        self.changes = {}
        self.change_number = 1000
        self.lost_before = 0
        self.page_size = page_size
        self.on_page = lambda: None

    @property
    def start_page_token(self):
        return str(self.change_number + 1)

    def add(
        self,
        file_id,
        name=None,
        *,
        mime_type="text/csv",
        parent="root",
        created=None,
        owner="ana@example.org",
    ):
        self.clock += self.step
        self.files[file_id] = {
            "id": file_id,
            "name": name or f"{file_id}.csv",
            "mimeType": mime_type,
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
            "createdTime": created or drive_time(self.clock),
            "trashed": False,
        }
        if parent:
            self.files[file_id]["parents"] = [parent]
        if owner:
            self.files[file_id]["owners"] = [{"emailAddress": owner}]
        self.record(file_id)

    def edit(self, file_id, **fields):
        self.clock += self.step
        self.files[file_id].update(fields)
        self.record(file_id)

    def remove(self, file_id):
        self.clock += self.step
        del self.files[file_id]
        self.record(file_id)

    def record(self, file_id):
        # A new change of a file replaces its last change.
        self.change_number += 1
        self.changes[file_id] = (self.change_number, drive_time(self.clock))

    def lose_positions(self):
        self.lost_before = self.change_number + 1

    def answer(self, path, query):
        if path == "changes/startPageToken":
            return 200, {"kind": "drive#startPageToken", "startPageToken": self.start_page_token}
        if path == "files":
            folders = [
                {"id": file["id"], "name": file["name"]}
                for file in self.files.values()
                if file["mimeType"] == FOLDER and not file["trashed"]
            ]
            return 200, {"files": folders}
        return self.list_changes(query)

    def list_changes(self, query):
        start = int(query["pageToken"][0])
        if start < self.lost_before:
            return 410, refusal(410, "The page token is gone.")
        listed = sorted(
            (number, time, file_id)
            for file_id, (number, time) in self.changes.items()
            if number >= start
        )
        size = min(int(query["pageSize"][0]), self.page_size)
        answer = {"changes": []}
        for _, time, file_id in listed[:size]:
            change = {"fileId": file_id, "time": time, "removed": file_id not in self.files}
            if file_id in self.files:
                change["file"] = dict(self.files[file_id])
            answer["changes"].append(change)
        if len(listed) > size:
            answer["nextPageToken"] = str(listed[size][0])
        else:
            answer["newStartPageToken"] = self.start_page_token
        self.on_page()
        return 200, answer


class DriveApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        authorization = self.headers["Authorization"]
        path = url.path.removeprefix("/drive/v3/")
        query = parse_qs(url.query)
        self.server.requests.append((authorization, path, query))
        self.drive = self.server.drives[authorization]
        status, answer = self.drive.answer(path, query)
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def date_time_string(self, timestamp=None) -> str:
        # Google dates its answer with its own clock, to the second.
        return format_datetime(self.drive.clock, usegmt=True)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def drive_api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), DriveApi)
    server.drives = {}
    server.requests = []
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def sign_in(monkeypatch, google_drive, drive_api):
    async def get_access_token(connection):
        return f"ya29.{connection.id}"

    monkeypatch.setattr(Connection, "get_access_token", get_access_token)

    async def sign_in(drive):
        row = SimpleNamespace(id=f"sign-in-{len(drive_api.drives) + 1}")
        drive_api.drives[f"Bearer ya29.{row.id}"] = drive
        client = await google_drive.get_client(Connection(google_drive, row))
        client.url = f"http://127.0.0.1:{drive_api.server_port}"
        return client

    return sign_in


def file_ids(files):
    return [file["file_id"] for file in files]


async def test_the_first_poll_gives_the_position_and_the_time_of_google_and_no_old_file(
    drive_api, sign_in
):
    drive = Drive()
    drive.add("old")
    drive.clock = START + timedelta(milliseconds=400)
    client = await sign_in(drive)

    assert await client.list_new_files(None) == (
        {
            "page_token": "1002",
            "created_after": "2026-12-18T09:00:00.999000+00:00",
            "delivered_files": {},
        },
        [],
    )
    assert drive_api.requests == [
        ("Bearer ya29.sign-in-1", "changes/startPageToken", {"supportsAllDrives": ["true"]})
    ]


async def test_no_file_from_the_second_of_the_first_poll_is_new(sign_in):
    drive = Drive(step=timedelta(milliseconds=250))
    drive.add("before")
    client = await sign_in(drive)
    # Google dates the first poll, at 09:00:00.250, as 09:00:00.
    position, _ = await client.list_new_files(None)
    drive.add("after")
    drive.edit("before", name="renamed.csv")
    drive.add("next-second")

    _, files = await client.list_new_files(position)

    assert drive.files["next-second"]["createdTime"] == "2026-12-18T09:00:01.000Z"
    assert file_ids(files) == ["next-second"]


async def test_a_poll_gives_a_new_file_with_its_metadata_and_asks_drive_for_it(drive_api, sign_in):
    drive = Drive(page_size=1)
    client = await sign_in(drive)
    position, _ = await client.list_new_files(None)
    drive.add("report", "Report.pdf", mime_type="application/pdf", parent="folder-3")
    drive.add("shared", owner=None, parent=None)

    position, files = await client.list_new_files(position)

    assert files == [
        {
            "file_id": "report",
            "name": "Report.pdf",
            "mime_type": "application/pdf",
            "folder_id": "folder-3",
            "owner": "ana@example.org",
            "url": "https://drive.google.com/file/d/report/view",
        },
        {
            "file_id": "shared",
            "name": "shared.csv",
            "mime_type": "text/csv",
            "folder_id": None,
            "owner": None,
            "url": "https://drive.google.com/file/d/shared/view",
        },
    ]
    changes = {
        "fields": [
            "nextPageToken, newStartPageToken, changes(time, file(id, name, mimeType, parents, "
            "owners(emailAddress), webViewLink, createdTime, trashed))"
        ],
        "supportsAllDrives": ["true"],
    }
    assert [query for _, _, query in drive_api.requests[1:]] == [
        {**changes, "pageToken": ["1001"], "pageSize": ["1000"]},
        {**changes, "pageToken": ["1002"], "pageSize": ["999"]},
    ]
    assert position["page_token"] == drive.start_page_token


async def test_an_edit_a_move_a_share_a_folder_a_trash_and_a_removal_give_no_new_file(sign_in):
    drive = Drive(page_size=2)
    drive.add("edited")
    drive.add("moved")
    client = await sign_in(drive)
    position, _ = await client.list_new_files(None)
    drive.edit("edited", name="edited.csv")
    drive.edit("moved", parents=["folder-2"])
    drive.add("shared", created=drive_time(START - timedelta(days=30)), owner="bob@example.org")
    drive.add("folder", "Receipts", mime_type=FOLDER)
    drive.add("trashed")
    drive.edit("trashed", trashed=True)
    drive.add("removed")
    drive.remove("removed")
    drive.add("new")

    _, files = await client.list_new_files(position)

    assert file_ids(files) == ["new"]


async def test_a_file_that_drive_lists_again_on_a_later_page_comes_once(sign_in):
    drive = Drive(page_size=1)
    client = await sign_in(drive)
    position, _ = await client.list_new_files(None)
    drive.add("a")
    drive.add("b")

    def edit_once():
        drive.on_page = lambda: None
        drive.edit("a", name="renamed.csv")

    # The edit moves the change of a to the end, after the page that held it.
    drive.on_page = edit_once
    _, files = await client.list_new_files(position)

    assert file_ids(files) == ["a", "b"]


async def test_a_burst_over_fifty_files_comes_over_two_polls_with_each_file_once(sign_in):
    drive = Drive(page_size=7)
    client = await sign_in(drive)
    start, _ = await client.list_new_files(None)
    burst = [f"file-{number:02d}" for number in range(60)]
    for file_id in burst:
        drive.add(file_id)

    first, files = await client.list_new_files(start)

    assert file_ids(files) == burst[:50]
    # The next poll reads the same changes again, so the position keeps their page token.
    assert first == {
        **start,
        "delivered_files": {file_id: drive.files[file_id]["createdTime"] for file_id in burst[:50]},
    }
    # Druks runs a failed poll again with the same position.
    assert await client.list_new_files(start) == (first, files)
    drive.edit("file-03", name="again.csv")
    second, files = await client.list_new_files(first)

    assert file_ids(files) == burst[50:]
    assert second == {
        "page_token": drive.start_page_token,
        "created_after": drive.clock.isoformat(),
        "delivered_files": {},
    }


async def test_the_start_moves_on_only_after_a_poll_reads_each_change_of_drive(sign_in):
    drive = Drive(page_size=1000)
    old = [f"old-{number:03d}" for number in range(999)]
    for file_id in old:
        drive.add(file_id)
    client = await sign_in(drive)
    start, _ = await client.list_new_files(None)
    drive.add("first")
    for file_id in old:
        drive.edit(file_id, name="renamed.csv")
    drive.add("second")

    # The poll reads 1,000 changes, and Drive has more.
    first, files = await client.list_new_files(start)
    assert file_ids(files) == ["first"]
    assert first["created_after"] == start["created_after"]
    assert first["delivered_files"] == {"first": drive.files["first"]["createdTime"]}

    second, files = await client.list_new_files(first)
    assert file_ids(files) == ["second"]
    assert second["created_after"] == drive.clock.isoformat()
    assert second["delivered_files"] == {}

    # The poll reads 1,000 changes, and they are the last changes of Drive.
    drive.edit("first", name="renamed.csv")
    drive.add("third")
    for file_id in old[:998]:
        drive.edit(file_id, name="again.csv")
    third, files = await client.list_new_files(second)
    assert file_ids(files) == ["third"]
    assert third["created_after"] == drive.clock.isoformat()
    assert third["delivered_files"] == {}


async def test_a_folder_by_name_or_by_id_keeps_the_new_files_in_it(sign_in):
    drives = [Drive(), Drive()]
    clients = [await sign_in(drive) for drive in drives]
    starts = [(await client.list_new_files(None))[0] for client in clients]
    for drive, folder_id in zip(drives, ["folder-3", "folder-9"], strict=True):
        drive.add(folder_id, "Receipts", mime_type=FOLDER)
        drive.add("receipt", parent=folder_id)
        drive.add("note")

    by_name = [
        (await client.list_new_files(start, folder="Receipts"))[1]
        for client, start in zip(clients, starts, strict=True)
    ]
    _, by_id = await clients[0].list_new_files(starts[0], folder="folder-3")
    _, unrestricted = await clients[0].list_new_files(starts[0])

    assert [[file["folder_id"] for file in files] for files in by_name] == [
        ["folder-3"],
        ["folder-9"],
    ]
    assert file_ids(by_id) == ["receipt"]
    assert file_ids(unrestricted) == ["receipt", "note"]


async def test_a_missing_folder_gives_the_position_of_now_and_a_name_of_two_folders_raises(
    drive_api, sign_in
):
    drive = Drive()
    drive.add("folder-3", "Receipts", mime_type=FOLDER)
    client = await sign_in(drive)
    start, _ = await client.list_new_files(None)
    drive.add("receipt", parent="folder-3")

    assert await client.list_new_files(start, folder="Invoices") == (
        {
            "page_token": drive.start_page_token,
            "created_after": drive.clock.replace(microsecond=999000).isoformat(),
            "delivered_files": {},
        },
        [],
    )
    assert [(path, query) for _, path, query in drive_api.requests[1:]] == [
        (
            "files",
            {
                "q": [f"mimeType = '{FOLDER}' and trashed = false"],
                "fields": ["nextPageToken, files(id, name)"],
                "pageSize": ["1000"],
                "supportsAllDrives": ["true"],
            },
        ),
        ("changes/startPageToken", {"supportsAllDrives": ["true"]}),
    ]

    drive.add("folder-4", "Receipts", mime_type=FOLDER)
    with pytest.raises(GoogleError) as raised:
        await client.list_new_files(start, folder="Receipts")
    assert str(raised.value) == (
        "2 folders in Google Drive have the name 'Receipts'. Give the ID of the folder."
    )


async def test_a_position_that_drive_lost_goes_on_from_now(drive_api, sign_in):
    drive = Drive()
    client = await sign_in(drive)
    start, _ = await client.list_new_files(None)
    drive.add("lost")
    drive.lose_positions()

    position, files = await client.list_new_files(start)

    assert files == []
    assert position == {
        "page_token": drive.start_page_token,
        "created_after": drive.clock.replace(microsecond=999000).isoformat(),
        "delivered_files": {},
    }
    assert [path for _, path, _ in drive_api.requests[1:]] == [
        "changes",
        "changes/startPageToken",
    ]
    # The file is older than the new start, so an edit of it gives no file.
    drive.edit("lost", name="renamed.csv")
    drive.add("next")
    _, files = await client.list_new_files(position)
    assert file_ids(files) == ["next"]


async def test_list_changes_asks_for_the_rest_of_the_limit_and_stops_where_a_page_ends(
    drive_api, sign_in
):
    drive = Drive(page_size=2)
    client = await sign_in(drive)
    position, _ = await client.list_changes(None)
    for file_id in "abcdefg":
        drive.add(file_id)
    params = {"fields": "changes(fileId)"}

    position, changes = await client.list_changes(position, params=params, limit=5)
    assert [change["fileId"] for change in changes] == list("abcde")
    position, changes = await client.list_changes(position, params=params, limit=5)
    assert [change["fileId"] for change in changes] == list("fg")

    assert position == drive.start_page_token
    queries = [query for _, path, query in drive_api.requests if path == "changes"]
    assert [(query["pageToken"], query["pageSize"]) for query in queries] == [
        (["1001"], ["5"]),
        (["1003"], ["3"]),
        (["1005"], ["1"]),
        (["1006"], ["5"]),
    ]
    assert {query["fields"][0] for query in queries} == {
        "nextPageToken, newStartPageToken, changes(fileId)"
    }
