from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

DRIVE = "https://graph.microsoft.com/v1.0/me/drive"
# A name with a space, a # and a letter that is not ASCII. Unencoded, the # would end the path.
REPORT = "/Q3 Reports/Relatório #2.csv"
REPORT_URL = f"{DRIVE}/root:/Q3%20Reports/Relat%C3%B3rio%20%232.csv:"


@pytest.fixture
async def drive(declared_services, monkeypatch):
    # No app of the suite uses OneDrive, so only these tests declare it.
    onedrive = import_module("druks.services.onedrive").Onedrive
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    return await onedrive.get_client(Connection(onedrive, SimpleNamespace(id="sign-in-1")))


async def test_each_call_sends_graph_the_path_of_the_item_with_the_token_of_the_sign_in(
    drive, microsoft
):
    top = {"value": [{"id": "01FOLDER", "name": "Q3 Reports", "folder": {"childCount": 1}}]}
    folder = {"value": [{"id": "01REPORT", "name": "Relatório #2.csv", "size": 8}]}
    report = {"id": "01REPORT", "name": "Relatório #2.csv", "file": {"mimeType": "text/csv"}}
    summary = {"id": "01SUMMARY", "name": "Summary.txt", "size": 6}
    microsoft.answers = [
        httpx.Response(200, json=top),
        httpx.Response(200, json=folder),
        httpx.Response(200, json=report),
        httpx.Response(201, json=summary),
    ]

    assert await drive.list_children("") == top
    assert await drive.list_children("/Q3 Reports", {"$top": 50}) == folder
    assert await drive.get_item(REPORT) == report
    assert await drive.upload("/Q3 Reports/Summary.txt", b"2 rows", "fail") == summary

    assert [(request.method, request.url) for request in microsoft.requests] == [
        ("GET", httpx.URL(f"{DRIVE}/root/children")),
        ("GET", httpx.URL(f"{DRIVE}/root:/Q3%20Reports:/children", params={"$top": 50})),
        ("GET", httpx.URL(REPORT_URL)),
        (
            "PUT",
            httpx.URL(
                f"{DRIVE}/root:/Q3%20Reports/Summary.txt:/content",
                params={"@microsoft.graph.conflictBehavior": "fail"},
            ),
        ),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    uploaded = microsoft.requests[3]
    assert uploaded.headers["Content-Type"] == "application/octet-stream"
    assert uploaded.content == b"2 rows"


async def test_a_download_follows_graph_to_the_download_host_without_the_token(drive, microsoft):
    # Graph redirects a download to a preauthenticated URL on a host of SharePoint.
    download_url = (
        "https://contoso-my.sharepoint.com/personal/ana_contoso_com/_layouts/15/download.aspx"
        "?UniqueId=4d2f7b1c-5e3a-4f1b-9c2d-0a1b2c3d4e5f&tempauth=v1.e30"
    )
    microsoft.answers = [
        httpx.Response(302, headers={"Location": download_url}),
        httpx.Response(200, content=b"a,b\n1,2\n"),
    ]

    assert await drive.download(REPORT) == b"a,b\n1,2\n"

    to_graph, to_download_host = microsoft.requests
    assert to_graph.url == httpx.URL(f"{REPORT_URL}/content")
    assert to_graph.headers["Authorization"] == "Bearer at-graph"
    assert to_download_host.url == httpx.URL(download_url)
    assert "Authorization" not in to_download_host.headers
