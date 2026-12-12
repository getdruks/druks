import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

GRAPH = "https://graph.microsoft.com/v1.0"
TEAM = "172b0cce-e65d-44ce-9a49-91d9f2e8493a"
CHANNEL = "19:561fbdbbfca848a484f0a6f00ce9dbbd@thread.tacv2"
CHANNEL_URL = f"{GRAPH}/teams/{TEAM}/channels/19%3A561fbdbbfca848a484f0a6f00ce9dbbd%40thread.tacv2"


@pytest.fixture
def microsoft_teams(declared_services):
    # No app of the suite uses Microsoft Teams, so only these tests declare it.
    return import_module("druks.services.microsoft_teams").MicrosoftTeams


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(
    microsoft_teams, microsoft, monkeypatch
):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(microsoft_teams, SimpleNamespace(id="sign-in-1"))
    teams = await microsoft_teams.get_client(connection)
    joined = {"value": [{"id": TEAM, "displayName": "Orders"}]}
    channels = {"value": [{"id": CHANNEL, "displayName": "General", "membershipType": "standard"}]}
    # Graph writes the channel id of a next link as it is, not encoded.
    next_link = f"{GRAPH}/teams/{TEAM}/channels/{CHANNEL}/messages?$skiptoken=page-2"
    page = {"value": [{"id": "1616990032035", "replies": []}], "@odata.nextLink": next_link}
    next_page = {"value": [{"id": "1616965872395", "replies": []}]}
    message = {"body": {"contentType": "html", "content": "Order <b>1042</b> shipped."}}
    posted = {"id": "1616990171266", "from": {"user": {"displayName": "Ana Lima"}}}
    reply = {"body": {"content": "The tracking number is 1Z999."}}
    replied = {"id": "1616990172000", "replyToId": "1616990171266"}
    microsoft.answers = [
        httpx.Response(200, json=joined),
        httpx.Response(200, json=channels),
        httpx.Response(200, json=page),
        httpx.Response(200, json=next_page),
        httpx.Response(201, json=posted),
        httpx.Response(201, json=replied),
    ]

    assert await teams.list_joined_teams() == joined
    assert await teams.list_channels(TEAM) == channels
    assert await teams.list_messages(TEAM, CHANNEL, {"$top": 1, "$expand": "replies"}) == page
    assert await teams.get_next_page(next_link) == next_page
    assert await teams.send_message(TEAM, CHANNEL, message) == posted
    assert await teams.send_reply(TEAM, CHANNEL, "1616990171266", reply) == replied

    assert [(request.method, request.url) for request in microsoft.requests] == [
        ("GET", httpx.URL(f"{GRAPH}/me/joinedTeams")),
        ("GET", httpx.URL(f"{GRAPH}/teams/{TEAM}/channels")),
        ("GET", httpx.URL(f"{CHANNEL_URL}/messages", params={"$top": 1, "$expand": "replies"})),
        ("GET", httpx.URL(next_link)),
        ("POST", httpx.URL(f"{CHANNEL_URL}/messages")),
        ("POST", httpx.URL(f"{CHANNEL_URL}/messages/1616990171266/replies")),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    assert json.loads(microsoft.requests[4].content) == message
    assert json.loads(microsoft.requests[5].content) == reply
