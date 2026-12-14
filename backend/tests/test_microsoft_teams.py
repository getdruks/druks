import json
import logging
import zipfile
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl

import httpx
import pytest
from conftest import connect_service, set_endpoint
from druks.registry import service_registry
from druks.services import Connection, ServiceConnectError

GRAPH = "https://graph.microsoft.com/v1.0"
TEAM = "172b0cce-e65d-44ce-9a49-91d9f2e8493a"
CHANNEL = "19:561fbdbbfca848a484f0a6f00ce9dbbd@thread.tacv2"
CHANNEL_URL = f"{GRAPH}/teams/{TEAM}/channels/19%3A561fbdbbfca848a484f0a6f00ce9dbbd%40thread.tacv2"
TENANT = "0f3c5b2a-1111-4222-8333-444455556666"
CLIENT = "6731de76-14a6-49ae-97bc-6eba6914391e"
PASTE = {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": "secret-1"}


@pytest.fixture
def microsoft_teams(declared_services):
    # No app of the suite uses Microsoft Teams, so only these tests declare it.
    service = import_module("druks.services.microsoft_teams").MicrosoftTeams
    service_registry.register(service)
    return service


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


async def test_the_card_asks_entra_for_an_app_token_with_the_paste(
    microsoft_teams, druks_db, microsoft
):
    microsoft.answers = [httpx.Response(200, json={"access_token": "at-app"})]

    card = await microsoft_teams.connect(PASTE)

    assert card.identity == {"tenant_id": TENANT, "client_id": CLIENT}
    [request] = microsoft.requests
    assert request.url == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
    assert dict(parse_qsl(request.content.decode())) == {
        "grant_type": "client_credentials",
        "client_id": CLIENT,
        "client_secret": "secret-1",
        "scope": "https://graph.microsoft.com/.default",
    }


async def test_the_card_refuses_a_paste_that_entra_refuses(microsoft_teams, druks_db, microsoft):
    refusal = {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client."}
    microsoft.answers = [httpx.Response(401, json=refusal)]

    with pytest.raises(ServiceConnectError) as raised:
        await microsoft_teams.connect(PASTE)

    assert str(raised.value) == (
        "Microsoft Entra did not accept the Directory (tenant) ID, the Client ID and the "
        "Client secret. Copy the two IDs from the Overview page of the app registration. "
        "Paste the Value of the client secret, not its Secret ID."
    )
    assert not await microsoft_teams.is_set_up()


async def test_the_card_refuses_a_paste_when_entra_gives_no_answer(
    microsoft_teams, druks_db, monkeypatch, caplog
):
    async def fail(self, request):
        raise httpx.ConnectError("Name or service not known")

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await microsoft_teams.connect(PASTE)

    assert str(raised.value) == "Druks could not reach Microsoft Entra. Try again."
    assert "ConnectError" in caplog.text
    assert not await microsoft_teams.is_set_up()


async def test_the_card_asks_again_when_entra_fails_on_its_side(
    microsoft_teams, druks_db, microsoft
):
    microsoft.answers = [httpx.Response(503, json={"error": "temporarily_unavailable"})]

    with pytest.raises(ServiceConnectError) as raised:
        await microsoft_teams.connect(PASTE)

    assert str(raised.value) == "Druks could not reach Microsoft Entra. Try again."


async def test_an_admin_downloads_the_teams_app_of_the_card(microsoft_teams, druks_client):
    set_endpoint("https://druks.example")
    await connect_service(
        "microsoft_teams",
        identity={"tenant_id": TENANT, "client_id": CLIENT},
        secrets={"client_secret": "secret-1"},
    )

    response = await druks_client.get("/api/core/services/microsoft_teams/package")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    package = zipfile.ZipFile(BytesIO(response.content))
    assert package.namelist() == ["manifest.json", "color.png", "outline.png"]
    manifest = json.loads(package.read("manifest.json"))
    assert manifest["id"] == CLIENT
    assert manifest["bots"][0]["botId"] == CLIENT
    assert manifest["webApplicationInfo"] == {"id": CLIENT}
    assert manifest["developer"]["websiteUrl"] == "https://druks.example"


async def test_the_teams_app_is_not_found_without_the_card(druks_client):
    response = await druks_client.get("/api/core/services/microsoft_teams/package")

    assert response.status_code == 404
    assert response.json()["detail"] == "No service 'microsoft_teams'."
