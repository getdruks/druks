import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

WORKBOOK = "https://graph.microsoft.com/v1.0/drives/drive-1/items/item-1/workbook"


@pytest.fixture
def microsoft_excel(declared_services):
    # No app of the suite uses Microsoft Excel, so only these tests declare it.
    return import_module("druks.services.microsoft_excel").MicrosoftExcel


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(
    microsoft_excel, microsoft, monkeypatch
):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(microsoft_excel, SimpleNamespace(id="sign-in-1"))
    excel = await microsoft_excel.get_client(connection)
    worksheets = {"value": [{"id": "{00000000-0001-0000-0000-000000000000}", "name": "Q1 Sales"}]}
    tables = {"value": [{"id": "{4D2F7B1C-0000-0000-0000-000000000001}", "name": "Orders"}]}
    cells = {"address": "'Q1 Sales'!A1:C1", "formulas": [[46367, "Ana Lima", "=2*60"]]}
    update = {"values": [["Shipped"]]}
    updated = {"address": "'Q1 Sales'!D2", "values": [["Shipped"]]}
    # A date as the serial that Excel keeps, 11 December 2026, and a formula as a string.
    rows = {"values": [[46367, "Ana Lima", "=2*60"]]}
    added = {"index": 0, "values": [[46367, "Ana Lima", 120]]}
    microsoft.answers = [
        httpx.Response(200, json=worksheets),
        httpx.Response(200, json=tables),
        httpx.Response(200, json=cells),
        httpx.Response(200, json=updated),
        httpx.Response(201, json=added),
    ]

    assert await excel.list_worksheets("drive-1", "item-1") == worksheets
    assert await excel.list_tables("drive-1", "item-1") == tables
    assert await excel.get_range("drive-1", "item-1", "Q1 Sales", "'Q1 Sales'!A1:C1") == cells
    assert await excel.update_range("drive-1", "item-1", "Q1 Sales", "D2", update) == updated
    assert await excel.add_table_rows("drive-1", "item-1", "Orders", rows) == added

    assert [(request.method, str(request.url)) for request in microsoft.requests] == [
        ("GET", f"{WORKBOOK}/worksheets"),
        ("GET", f"{WORKBOOK}/tables"),
        (
            "GET",
            f"{WORKBOOK}/worksheets/Q1%20Sales/range(address='%27%27Q1%20Sales%27%27%21A1%3AC1')",
        ),
        ("PATCH", f"{WORKBOOK}/worksheets/Q1%20Sales/range(address='D2')"),
        ("POST", f"{WORKBOOK}/tables/Orders/rows"),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    assert json.loads(microsoft.requests[3].content) == update
    assert json.loads(microsoft.requests[4].content) == rows
