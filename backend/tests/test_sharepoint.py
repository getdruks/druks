import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

GRAPH = "https://graph.microsoft.com/v1.0"
SITE = (
    "contoso.sharepoint.com,2C712604-1370-44E7-A1F5-426573FDA80A,"
    "2D2244C3-251A-49EA-93A8-39E1C3A060FE"
)
LIST = "243bca4b-4e5e-45af-b37d-25f6135a740d"
# The client encodes the commas of a site id, as Graph's own SDKs do.
SITE_URL = (
    f"{GRAPH}/sites/contoso.sharepoint.com%2C2C712604-1370-44E7-A1F5-426573FDA80A"
    "%2C2D2244C3-251A-49EA-93A8-39E1C3A060FE"
)
LIST_URL = f"{SITE_URL}/lists/{LIST}"
ETAG = '"0ba2dd51-a2a4-4e8f-a48e-a2b3e93ea5b0,2"'


@pytest.fixture
def sharepoint(declared_services):
    # No app of the suite uses SharePoint, so only these tests declare it.
    return import_module("druks.services.sharepoint").Sharepoint


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(
    sharepoint, microsoft, monkeypatch
):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(sharepoint, SimpleNamespace(id="sign-in-1"))
    client = await sharepoint.get_client(connection)
    site = {"id": SITE, "webUrl": "https://contoso.sharepoint.com/sites/Order%20Desk"}
    lists = {"value": [{"id": LIST, "displayName": "Orders", "list": {"template": "genericList"}}]}
    order = {"id": "1", "eTag": ETAG, "fields": {"Title": "Order 1042", "Status": "Open"}}
    # A next link can hold the commas of the site id as they are.
    next_link = f"{GRAPH}/sites/{SITE}/lists/{LIST}/items?$expand=fields&$skiptoken=UGFnZWQ9VFJVRQ"
    page = {"value": [order], "@odata.nextLink": next_link}
    next_page = {"value": [{"id": "2", "fields": {"Title": "Order 1043", "Status": "Open"}}]}
    new = {"fields": {"Title": "Order 1044", "Status": "Open"}}
    created = {"id": "3", **new}
    change = {"Status": "Shipped"}
    changed = {"@odata.etag": '"0ba2dd51-a2a4-4e8f-a48e-a2b3e93ea5b0,3"', "Status": "Shipped"}
    microsoft.answers = [
        httpx.Response(200, json=site),
        httpx.Response(200, json=lists),
        httpx.Response(200, json=page),
        httpx.Response(200, json=next_page),
        httpx.Response(200, json=order),
        httpx.Response(201, json=created),
        httpx.Response(200, json=changed),
    ]

    assert await client.get_site("contoso.sharepoint.com", "/sites/Order Desk") == site
    assert await client.list_lists(SITE) == lists
    assert await client.list_items(SITE, LIST, {"$top": 1}) == page
    assert await client.get_next_page(next_link) == next_page
    assert await client.get_item(SITE, LIST, "1") == order
    assert await client.create_item(SITE, LIST, new) == created
    assert await client.update_item(SITE, LIST, "1", change, ETAG) == changed

    assert [(request.method, request.url) for request in microsoft.requests] == [
        ("GET", httpx.URL(f"{GRAPH}/sites/contoso.sharepoint.com:/sites/Order%20Desk")),
        ("GET", httpx.URL(f"{SITE_URL}/lists")),
        ("GET", httpx.URL(f"{LIST_URL}/items", params={"$expand": "fields", "$top": 1})),
        ("GET", httpx.URL(next_link)),
        ("GET", httpx.URL(f"{LIST_URL}/items/1", params={"$expand": "fields"})),
        ("POST", httpx.URL(f"{LIST_URL}/items")),
        ("PATCH", httpx.URL(f"{LIST_URL}/items/1/fields")),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    assert json.loads(microsoft.requests[5].content) == new
    assert json.loads(microsoft.requests[6].content) == change
    assert microsoft.requests[6].headers["If-Match"] == ETAG
