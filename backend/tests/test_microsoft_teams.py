import json
import logging
import zipfile
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl

import httpx
import pytest
from conftest import bind_ambient_session, connect_service, set_endpoint
from druks.models import Base
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, ServiceConnectError
from druks.services.microsoft import MicrosoftError
from druks.services.microsoft_teams import MicrosoftTeams
from druks.settings import configure_settings, get_settings

GRAPH = "https://graph.microsoft.com/v1.0"
TEAM = "172b0cce-e65d-44ce-9a49-91d9f2e8493a"
CHANNEL = "19:561fbdbbfca848a484f0a6f00ce9dbbd@thread.tacv2"
CHANNEL_URL = f"{GRAPH}/teams/{TEAM}/channels/19%3A561fbdbbfca848a484f0a6f00ce9dbbd%40thread.tacv2"
TENANT = "0f3c5b2a-1111-4222-8333-444455556666"
CLIENT = "6731de76-14a6-49ae-97bc-6eba6914391e"
PASTE = {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": "secret-1"}


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(microsoft, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(MicrosoftTeams, SimpleNamespace(id="sign-in-1"))
    teams = await MicrosoftTeams.get_client(connection)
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


async def test_the_card_asks_entra_for_an_app_token_with_the_paste(druks_db, microsoft):
    microsoft.answers = [httpx.Response(200, json={"access_token": "at-app"})]

    card = await MicrosoftTeams.connect(PASTE)

    assert card.identity == {"tenant_id": TENANT, "client_id": CLIENT}
    [request] = microsoft.requests
    assert request.url == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
    assert dict(parse_qsl(request.content.decode())) == {
        "grant_type": "client_credentials",
        "client_id": CLIENT,
        "client_secret": "secret-1",
        "scope": "https://graph.microsoft.com/.default",
    }


async def test_the_card_refuses_a_paste_that_entra_refuses(druks_db, microsoft):
    refusal = {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client."}
    microsoft.answers = [httpx.Response(401, json=refusal)]

    with pytest.raises(ServiceConnectError) as raised:
        await MicrosoftTeams.connect(PASTE)

    assert str(raised.value) == (
        "Microsoft Entra did not accept the Directory (tenant) ID, the Client ID and the "
        "Client secret. Copy the two IDs from the Overview page of the app registration. "
        "Paste the Value of the client secret, not its Secret ID."
    )
    assert not await MicrosoftTeams.is_set_up()


async def test_the_card_refuses_a_paste_when_entra_gives_no_answer(druks_db, monkeypatch, caplog):
    async def fail(self, request):
        raise httpx.ConnectError("Name or service not known")

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await MicrosoftTeams.connect(PASTE)

    assert str(raised.value) == "Druks could not reach Microsoft Entra. Try again."
    assert "ConnectError" in caplog.text
    assert not await MicrosoftTeams.is_set_up()


async def test_the_card_asks_again_when_entra_fails_on_its_side(druks_db, microsoft):
    microsoft.answers = [httpx.Response(503, json={"error": "temporarily_unavailable"})]

    with pytest.raises(ServiceConnectError) as raised:
        await MicrosoftTeams.connect(PASTE)

    assert str(raised.value) == "Druks could not reach Microsoft Entra. Try again."


async def test_an_admin_downloads_the_teams_app_of_the_card(druks_client):
    set_endpoint("https://druks.example")
    await connect_service(
        "microsoft_teams",
        identity={"tenant_id": TENANT, "client_id": CLIENT},
        secrets={"client_secret": "secret-1"},
    )

    response = await druks_client.get("/api/apps/core/services/microsoft_teams/package")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    package = zipfile.ZipFile(BytesIO(response.content))
    assert package.namelist() == ["manifest.json", "color.png", "outline.png"]
    manifest = json.loads(package.read("manifest.json"))
    assert manifest["id"] == CLIENT
    assert manifest["bots"][0]["botId"] == CLIENT
    assert manifest["bots"][0]["supportsFiles"] is True
    assert manifest["webApplicationInfo"] == {"id": CLIENT}
    assert manifest["developer"]["websiteUrl"] == "https://druks.example"


async def test_the_teams_app_is_not_found_when_druks_toml_turns_the_card_off(druks_client):
    services = {"microsoft_teams": {"enabled": False}}
    configure_settings(get_settings().model_copy(update={"services": services}))

    response = await druks_client.get("/api/apps/core/services/microsoft_teams/package")

    assert response.status_code == 404
    assert response.json()["detail"] == "No service 'microsoft_teams'."


async def connect_card(session) -> None:
    bind_ambient_session(session)
    await connect_service(
        "microsoft_teams",
        identity={"tenant_id": TENANT, "client_id": CLIENT},
        secrets={"client_secret": "secret-1"},
    )
    await session.commit()


async def test_the_vault_keeps_the_bots_token_until_shortly_before_it_ends(druks_db, microsoft):
    await connect_card(druks_db)
    microsoft.answers = [
        httpx.Response(200, json={"access_token": "at-bot-1", "expires_in": 3600}),
        httpx.Response(200, json={"access_token": "at-bot-2", "expires_in": 3600}),
    ]

    assert await MicrosoftTeams.get_app_token("bot") == "at-bot-1"
    assert await MicrosoftTeams.get_app_token("bot") == "at-bot-1"

    [request] = microsoft.requests
    assert request.url == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
    assert dict(parse_qsl(request.content.decode())) == {
        "grant_type": "client_credentials",
        "client_id": CLIENT,
        "client_secret": "secret-1",
        "scope": "https://api.botframework.com/.default",
    }
    [kept] = await VaultSecret.list_tokens(
        druks_db, Audience.resource("microsoft_teams", "bot", CLIENT)
    )
    kept.expires_at = Base.utc_now() + timedelta(minutes=4)
    await druks_db.commit()

    assert await MicrosoftTeams.get_app_token("bot") == "at-bot-2"


async def test_the_bot_reads_graph_with_a_token_of_its_own(druks_db, microsoft):
    await connect_card(druks_db)
    microsoft.answers = [
        httpx.Response(200, json={"access_token": "at-bot-1", "expires_in": 3600}),
        httpx.Response(200, json={"access_token": "at-graph-1", "expires_in": 3600}),
    ]

    assert await MicrosoftTeams.get_app_token("bot") == "at-bot-1"
    assert await MicrosoftTeams.get_app_token("graph") == "at-graph-1"

    scopes = [dict(parse_qsl(request.content.decode()))["scope"] for request in microsoft.requests]
    assert scopes == [
        "https://api.botframework.com/.default",
        "https://graph.microsoft.com/.default",
    ]


async def test_the_bot_gets_no_token_with_a_secret_that_entra_refuses(druks_db, microsoft):
    await connect_card(druks_db)
    refusal = {"error": "invalid_client", "error_description": "AADSTS7000222: expired."}
    microsoft.answers = [httpx.Response(401, json=refusal)]

    with pytest.raises(MicrosoftError) as raised:
        await MicrosoftTeams.get_app_token("bot")

    assert str(raised.value) == (
        "Microsoft Entra gave the bot no token: invalid_client. Add a new client secret to "
        "the app registration, and paste it on the Microsoft Teams card."
    )


async def test_a_sign_in_records_who_the_person_is_in_the_tenant(druks_db, microsoft):
    await connect_card(druks_db)
    user = {"id": "8a1f3c7e-2222-4333-8444-555566667777", "mail": "ana@example.com"}
    microsoft.answers = [httpx.Response(200, json={**user, "displayName": "Ana Lima"})]

    identity = await MicrosoftTeams.Authentication.get_identity("at-ana")

    assert (identity["authority"], identity["subject"]) == (
        f"https://login.microsoftonline.com/{TENANT}/v2.0",
        user["id"],
    )


async def test_a_failure_on_entras_side_does_not_ask_for_a_new_secret(druks_db, microsoft):
    await connect_card(druks_db)
    microsoft.answers = [httpx.Response(503, text="Service Unavailable")]

    with pytest.raises(MicrosoftError) as raised:
        await MicrosoftTeams.get_app_token("bot")

    assert str(raised.value) == "Microsoft Entra answered the token request with HTTP 503"


async def test_the_bot_follows_the_file_address_to_where_teams_keeps_the_file(microsoft):
    stored = "https://contoso-my.sharepoint.com/personal/ana/plan.pdf"
    microsoft.answers = [
        httpx.Response(302, headers={"location": stored}),
        httpx.Response(200, content=b"%PDF"),
    ]

    content = await MicrosoftTeams.download_file(
        {"name": "plan.pdf", "content": {"downloadUrl": "https://teams.example/plan?tempauth=v1"}}
    )

    assert content == b"%PDF"
    assert str(microsoft.requests[1].url) == stored


async def test_a_file_that_teams_does_not_answer_for_names_the_file_and_not_its_address(
    monkeypatch,
):
    async def fail(self, request):
        raise httpx.ConnectError("Name or service not known")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(MicrosoftError) as raised:
        await MicrosoftTeams.download_file(
            {"name": "plan.pdf", "content": {"downloadUrl": "https://teams.example/p?tempauth=v1"}}
        )

    assert str(raised.value) == "Druks could not reach Teams to download plan.pdf: ConnectError"
