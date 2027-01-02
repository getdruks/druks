import base64
import hashlib
import hmac
import re
import time
from operator import attrgetter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import bind_ambient_session, connect_service
from druks import registry
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent, AgentChannel
from druks.apps import App, loader
from druks.chat import Bot, service
from druks.chat.bots import service as bot_service
from druks.chat.channels.calls import webhooks
from druks.chat.channels.calls.channel import CallsChannel
from druks.chat.channels.calls.constants import CALL_PROMPT
from druks.chat.channels.calls.services import Voice
from druks.chat.constants import (
    CONVERSATION_HEADER,
    INTERNAL_MESSAGES_PROMPT,
    PARKED_FOR_REVIEW_MESSAGE,
)
from druks.chat.enums import MessageState
from druks.chat.models import Conversation
from druks.mcp.server import create_mcp_app
from druks.notifications.services import validate_in_app_answer
from druks.prompts import render_prompt
from druks.secrets.models import VaultSecret
from druks.services.twilio import Twilio
from druks.services.twilio.client import TwilioClient
from druks.settings import Sandbox
from druks.teams.models import Team
from druks.testing import seed_run
from druks_field_notes.workflows import Summarize
from fastapi import FastAPI
from sqlalchemy import func, select
from starlette.routing import Route
from test_agent_files import RELEASE
from test_agents import AGENT
from test_manifest_apps import APP_FILE, GUEST_SHELVES, load_records
from test_mcp_endpoint import _client
from test_whatsapp import ANA, user
from test_whatsapp import link as link_whatsapp

CALLER = "+15550199"
CALLS_URL = "https://hooks.test/_external/twilio/calls/"
CALLS_EVENTS = "/_external/calls/events/"


@pytest.fixture
def helpdesk(monkeypatch, declared_apps):
    class Helpdesk(App):
        name = "helpdesk"
        bot = Bot(prompt="helpdesk/bot.md", user_tools=("get_ticket",))

    installed = registry.iter_apps()
    monkeypatch.setattr(registry, "iter_apps", lambda: [*installed, Helpdesk])
    monkeypatch.setattr(service, "render_prompt", AsyncMock(return_value="Help with tickets."))
    yield Helpdesk


@pytest.fixture
def twilio(monkeypatch):
    """A fake Twilio account and Druks's public address."""
    calls = []
    settings = SimpleNamespace(
        sandbox=Sandbox(),
        urls=SimpleNamespace(webhook_base="https://hooks.test", mcp_url=""),
        timezone="UTC",
    )
    for module in (
        "druks.chat.channels.calls.channel",
        "druks.chat.channels.calls.webhooks",
        "druks.services.twilio.webhooks",
        "druks.mcp.inbound",
    ):
        monkeypatch.setattr(f"{module}.get_settings", lambda: settings)

    async def request(client, method, path, **values):
        calls.append((method, path, values.get("data")))
        if path == "/IncomingPhoneNumbers/PN2.json":
            return {"sid": "PN2", "phone_number": "+15550101"}
        return {"sid": "PN1", "phone_number": "+15550100"}

    monkeypatch.setattr(TwilioClient, "request", request)
    return calls


@pytest.fixture
async def voice(druks_db):
    bind_ambient_session(druks_db)
    await connect_service(
        "voice",
        identity={
            "model": "openai/gpt-realtime-mini",
            "voice_name": "",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        secrets={"api_key": "sk-voice"},
    )


@pytest.fixture
async def phone_agent(druks_db, druks_client, twilio):
    bind_ambient_session(druks_db)
    await connect_service("twilio", identity={"account_sid": "AC1"}, secrets={"api_key": "t"})
    channel = {"source": "call", "sid": "PN1", "instructions": "Ask one question at a time."}
    response = await druks_client.post("/api/agents", json={**AGENT, "channels": [channel]})
    assert response.status_code == 201
    return (await druks_client.get(f"/api/agents/{response.json()['id']}")).json()


def twilio_signature(url, fields):
    payload = url + "".join(f"{name}{fields[name]}" for name in sorted(fields))
    return base64.b64encode(hmac.new(b"t", payload.encode(), hashlib.sha1).digest()).decode()


async def link(session, app="helpdesk"):
    bind_ambient_session(session)
    await connect_service("twilio", identity={"account_sid": "AC1"}, secrets={"api_key": "t"})
    owner = await Account.create_for_bot(session, AccountKind.BOT)
    connection = await Twilio.link(session, owner, app=app, sid="PN1", calls_url=CALLS_URL)
    await session.refresh(connection, ["account"])
    return connection


async def call(session, connection, call_sid="CA1"):
    return await Conversation.get_or_create_for_user(
        session,
        connection,
        connection.account_id,
        source=CallsChannel.name,
        user_id=CALLER,
        user_name="",
        user_phone=CALLER,
        thread_id=call_sid,
    )


async def ring(client, **fields):
    signature = twilio_signature(CALLS_URL, fields)
    return await client.post(
        "/_external/twilio/calls/", data=fields, headers={"X-Twilio-Signature": signature}
    )


async def pick_up(client, token):
    signature = twilio_signature(webhooks.get_stream_url(token), {})
    return await client.post(
        CALLS_EVENTS, json={"action": "pickup", "token": token, "signature": signature}
    )


async def test_a_linked_number_sends_its_calls_to_druks_until_it_is_removed(
    druks_db, druks_client, helpdesk, twilio
):
    bind_ambient_session(druks_db)
    await connect_service("twilio", identity={"account_sid": "AC1"}, secrets={"api_key": "t"})

    added = await druks_client.post(
        "/api/chat/services/twilio/numbers", json={"app": "helpdesk", "sid": "PN1"}
    )

    assert added.status_code == 201
    connection = await druks_db.get(VaultSecret, added.json()["id"])
    assert connection.account.kind == AccountKind.BOT
    assert connection.identity == {"app": "helpdesk", "number": "+15550100", "sid": "PN1"}
    assert connection.secrets["signing_secret"]
    assert not await druks_db.scalar(
        select(func.count()).select_from(Account).where(Account.kind == AccountKind.BOT_ADMIN)
    )
    url_fields = {"VoiceUrl": CALLS_URL, "VoiceMethod": "POST"}
    assert twilio[-1] == ("POST", "/IncomingPhoneNumbers/PN1.json", url_fields)
    again = await druks_client.post(
        "/api/chat/services/twilio/numbers", json={"app": "helpdesk", "sid": "PN1"}
    )
    assert again.status_code == 409

    removed = await druks_client.delete(f"/api/chat/services/twilio/numbers/{connection.id}")

    assert removed.status_code == 204
    no_url = {"VoiceUrl": "", "VoiceMethod": "POST"}
    assert twilio[-1] == ("POST", "/IncomingPhoneNumbers/PN1.json", no_url)
    await druks_db.refresh(connection)
    assert connection.revoked_at


async def test_saving_a_phone_channel_links_the_number_without_an_app(
    druks_db, twilio, phone_agent
):
    [channel] = phone_agent["channels"]
    connection = await druks_db.get(VaultSecret, channel["connectionId"])
    assert channel["name"] == "+15550100"
    assert connection.identity == {"number": channel["name"], "sid": "PN1"}
    assert connection.account.kind == AccountKind.BOT
    assert twilio[-1] == (
        "POST",
        "/IncomingPhoneNumbers/PN1.json",
        {"VoiceUrl": CALLS_URL, "VoiceMethod": "POST"},
    )


async def test_a_save_keeps_the_link_when_only_the_instructions_change(
    druks_client, twilio, phone_agent
):
    [channel] = phone_agent["channels"]
    channel["instructions"] = "Ask for the date."
    twilio.clear()

    response = await druks_client.patch(
        f"/api/agents/{phone_agent['id']}", json={"channels": phone_agent["channels"]}
    )

    assert response.json()["channels"][0]["instructions"] == "Ask for the date."
    assert not twilio


async def save_guest_app(druks_client, phone_agent, name):
    [channel] = phone_agent["channels"]
    channel["guestApps"] = [name]
    response = await druks_client.patch(
        f"/api/agents/{phone_agent['id']}", json={"channels": phone_agent["channels"]}
    )
    assert response.is_success
    return channel["name"]


async def test_a_save_keeps_the_apps_of_the_phone_channel(
    manifests, declared_services, druks_db, druks_client, phone_agent
):
    await load_records(manifests, druks_db, "phone_books", GUEST_SHELVES)
    await save_guest_app(druks_client, phone_agent, "phone_books")
    agent = await druks_client.get(f"/api/agents/{phone_agent['id']}")
    assert agent.json()["channels"][0]["guestApps"] == ["phone_books"]


async def test_a_number_skips_removed_apps_and_apps_that_lost_their_guest_fields(
    manifests, declared_services, druks_db, druks_client, phone_agent
):
    await load_records(manifests, druks_db, "team_books")
    agent = await druks_db.get(Agent, phone_agent["id"])
    [channel] = agent.channels
    channel.guest_apps = ["removed", "team_books"]
    await druks_db.flush()
    number = await druks_db.get(VaultSecret, channel.connection_id)
    caller = await call(druks_db, number)
    caller.agent = agent

    _, prompt, tools = await service.get_agent(druks_db, caller)
    assert tools == ()
    assert "You have no tools here, so you can only talk." in prompt
    response = await druks_client.patch(
        f"/api/agents/{agent.id}", json={"channels": phone_agent["channels"]}
    )
    assert response.json()["channels"][0]["guestApps"] == []
    assert channel.guest_apps == ["removed", "team_books"]


async def test_each_number_gives_only_its_guest_actions_and_its_bots_tools(
    manifests, declared_services, druks_db, druks_client, phone_agent
):
    requests = """
records:
  - name: Request
    fields:
      - {name: sender, type: guest}
      - {name: subject, type: text, key: true}
workflows:
  - name: note_request
    record: Request
    steps: [{name: note, run: "true"}]
"""
    (manifests / "requests.yaml").write_text(
        APP_FILE.replace("peer_tracker", "requests") + requests
    )
    await load_records(manifests, druks_db, "library", GUEST_SHELVES)
    owner = await Account.create_for_bot(druks_db, AccountKind.BOT)
    whatsapp = await link_whatsapp(druks_db, owner, app="field_notes")
    [phone] = phone_agent["channels"]
    phone["guestApps"] = ["library"]
    phone_agent["channels"].append(
        {"source": "whatsapp", "connectionId": whatsapp.id, "guestApps": ["requests"]}
    )
    saved = await druks_client.patch(
        f"/api/agents/{phone_agent['id']}", json={"channels": phone_agent["channels"]}
    )
    assert saved.is_success
    number = await druks_db.get(VaultSecret, phone["connectionId"])
    caller = await call(druks_db, number)
    caller.agent = await druks_db.get(Agent, phone_agent["id"])
    chat = await Conversation.get_or_create_for_user(
        druks_db, whatsapp, owner.id, agent_id=caller.agent.id, **user(ANA)
    )

    assert set(service.get_agent_tools(caller)) == {
        "library_add_shelf",
        "library_remove_shelf",
        "library_list_shelf",
        "library_add_book",
        "library_edit_book",
        "library_remove_book",
        "library_list_book",
        "library_start_read_book",
        "library_start_sort_shelf",
    }
    _, prompt, tools = await service.get_agent(druks_db, chat)
    assert set(tools) == {
        "field_notes_jot_note",
        "requests_add_request",
        "requests_remove_request",
        "requests_list_request",
    }
    assert prompt.startswith(await render_prompt("field_notes/bot.md"))
    assert "requests — Follows what each peer ships." in prompt
    assert "library" not in prompt


async def test_the_guest_prompt_names_the_apps_and_the_rows_a_caller_can_use(
    manifests, declared_services, druks_db, druks_client, phone_agent, voice
):
    await load_records(manifests, druks_db, "reading_room", GUEST_SHELVES)
    guest_number = await save_guest_app(druks_client, phone_agent, "reading_room")
    answer = await ring(druks_client, CallSid="CA1", From=CALLER, To=guest_number)
    token = answer.text.partition("/_calls/")[2].partition('"')[0]
    prompt = (await pick_up(druks_client, token)).json()["prompt"]

    assert "reading_room" in prompt
    assert "Follows what each peer ships." in prompt
    assert "only this guest's own data" in prompt


async def test_the_key_of_a_number_reaches_only_the_rows_of_the_caller(
    manifests, declared_services, druks_db, druks_client, phone_agent, voice
):
    await load_records(manifests, druks_db, "book_room", GUEST_SHELVES)
    guest_number = await save_guest_app(druks_client, phone_agent, "book_room")
    api = FastAPI()
    loader.load(api)
    mcp = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", mcp, methods=["POST", "DELETE"], include_in_schema=False)
    )

    async def caller_client(caller, sid):
        answer = await ring(druks_client, CallSid=sid, From=caller, To=guest_number)
        token = answer.text.partition("/_calls/")[2].partition('"')[0]
        key = (await pick_up(druks_client, token)).json()["mcp"]
        return _client(api, key["bearer"], headers={CONVERSATION_HEADER: key["conversation"]})

    async with mcp.lifespan(api):
        async with await caller_client(CALLER, "CA1") as first:
            await first.call_tool("book_room_add_shelf", {"code": "top"})
            own = await first.call_tool("book_room_list_shelf", {})
        async with await caller_client("+15550198", "CA2") as second:
            other = await second.call_tool("book_room_list_shelf", {})

    assert [row["key"] for row in own.structured_content["rows"]] == ["top"]
    assert other.structured_content["rows"] == []


@pytest.fixture
async def agent_without_a_phone_number(druks_db, druks_client):
    agent = (await druks_client.post("/api/agents", json=AGENT)).json()
    phone = AgentChannel(agent_id=agent["id"], source="call")
    druks_db.add(phone)
    await druks_db.flush()
    return agent, phone


async def test_a_phone_channel_gets_its_first_number_without_an_unlink(
    druks_db, druks_client, twilio, agent_without_a_phone_number, monkeypatch
):
    agent, phone = agent_without_a_phone_number
    bind_ambient_session(druks_db)
    await connect_service("twilio", identity={"account_sid": "AC1"}, secrets={"api_key": "t"})
    unlink = AsyncMock()
    monkeypatch.setattr(CallsChannel, "unlink_number", unlink)

    response = await druks_client.patch(
        f"/api/agents/{agent['id']}", json={"channels": [{"source": "call", "sid": "PN1"}]}
    )

    [channel] = response.json()["channels"]
    assert channel["id"] == phone.id
    connection = await druks_db.get(VaultSecret, channel["connectionId"])
    assert connection.identity["sid"] == "PN1"
    unlink.assert_not_awaited()


@pytest.mark.parametrize("change", ["remove", "delete"])
async def test_losing_a_phone_channel_without_a_number_skips_unlink(
    druks_client, agent_without_a_phone_number, monkeypatch, change
):
    agent, _ = agent_without_a_phone_number
    unlink = AsyncMock()
    monkeypatch.setattr(CallsChannel, "unlink_number", unlink)
    url = f"/api/agents/{agent['id']}"
    if change == "delete":
        response = await druks_client.delete(url)
    else:
        response = await druks_client.patch(url, json={"channels": []})

    assert response.is_success
    unlink.assert_not_awaited()


async def test_replacing_the_phone_number_frees_the_first_number(
    druks_db, druks_client, twilio, phone_agent
):
    phone_agent["channels"] = [{"source": "call", "sid": "PN2"}]
    twilio.clear()

    response = await druks_client.patch(
        f"/api/agents/{phone_agent['id']}", json={"channels": phone_agent["channels"]}
    )

    assert response.is_success
    agent = await druks_client.get(f"/api/agents/{phone_agent['id']}")
    assert agent.json()["channels"][0]["name"] == "+15550101"
    assert await Twilio.list_linked_sids(druks_db) == {"PN2"}
    assert {path: data["VoiceUrl"] for method, path, data in twilio if method == "POST"} == {
        "/IncomingPhoneNumbers/PN1.json": "",
        "/IncomingPhoneNumbers/PN2.json": CALLS_URL,
    }


async def test_a_save_cannot_link_a_number_twice(druks_client, twilio, phone_agent):
    twilio.clear()
    phone_agent["channels"] = [{"source": "call", "sid": "PN1"}]

    response = await druks_client.patch(
        f"/api/agents/{phone_agent['id']}", json={"channels": phone_agent["channels"]}
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "This number is already linked. Remove it first."
    assert not twilio


@pytest.mark.parametrize("change", ["remove", "delete"])
async def test_losing_the_phone_channel_frees_the_number(
    druks_db, druks_client, twilio, phone_agent, change
):
    url = f"/api/agents/{phone_agent['id']}"
    if change == "delete":
        response = await druks_client.delete(url)
    else:
        response = await druks_client.patch(url, json={"channels": []})

    assert response.is_success
    assert not await Twilio.list_linked_sids(druks_db)
    assert twilio[-1] == (
        "POST",
        "/IncomingPhoneNumbers/PN1.json",
        {"VoiceUrl": "", "VoiceMethod": "POST"},
    )


async def test_a_save_that_the_file_of_the_agent_refuses_links_no_number(
    manifests, druks_db, druks_client, twilio
):
    bind_ambient_session(druks_db)
    await connect_service("twilio", identity={"account_sid": "AC1"}, secrets={"api_key": "t"})
    path = manifests / "release.md"
    path.write_text(RELEASE)
    await Agent.load_files(druks_db)
    [agent] = (await druks_client.get("/api/agents")).json()
    path.write_text(RELEASE + "\n")

    response = await druks_client.patch(
        f"/api/agents/{agent['id']}", json={"channels": [{"source": "call", "sid": "PN1"}]}
    )

    assert response.status_code == 422
    assert twilio == []


async def test_an_agents_number_answers_with_the_guest_agent_and_channel_instructions(
    druks_db, druks_client, phone_agent, voice
):
    [channel] = phone_agent["channels"]
    connection = await druks_db.get(VaultSecret, channel["connectionId"])
    answer = await ring(druks_client, CallSid="CA1", From=CALLER, To=channel["name"])
    [conversation] = await Conversation.list_for_connection(druks_db, connection.id)
    assert conversation.agent_id == phone_agent["id"]
    assert conversation.account_id == connection.account_id

    token = answer.text.partition("/_calls/")[2].partition('"')[0]
    pickup = (await pick_up(druks_client, token)).json()

    prompt = pickup["prompt"]
    assert prompt.startswith(await render_prompt("chat/bots/guest.md", apps=[]))
    assert "You have no tools here, so you can only talk." in prompt
    assert prompt.index(conversation.agent.prompt) < prompt.index(channel["instructions"])
    assert prompt.endswith(f"{INTERNAL_MESSAGES_PROMPT}\n\n{CALL_PROMPT}")
    key = await PersonalAccessToken.authenticate(druks_db, pickup["mcp"]["bearer"])
    assert key.allowed_tools == []


async def test_a_number_without_an_app_or_channel_rejects_the_call(
    druks_db, druks_client, twilio, voice
):
    await link(druks_db, app=None)
    answer = await ring(druks_client, CallSid="CA1", From=CALLER, To="+15550100")
    assert answer.text == "<Response><Reject/></Response>"


async def test_only_a_person_who_sees_the_agent_can_read_its_calls_and_lines(
    druks_db, druks_client, phone_agent, voice
):
    [channel] = phone_agent["channels"]
    await ring(druks_client, CallSid="CA1", From=CALLER, To=channel["name"])
    [conversation] = await Conversation.list_for_connection(druks_db, channel["connectionId"])
    await conversation.create_message(druks_db, "Can I book a visit?")
    calls = f"/api/chat/services/twilio/numbers/{channel['connectionId']}/calls"
    lines = f"{calls}/{conversation.id}"
    assert (await druks_client.get(calls)).json()[0]["id"] == conversation.id
    assert (await druks_client.get(lines)).json()[0]["text"] == "Can I book a visit?"

    agent = await druks_db.get(Agent, phone_agent["id"])
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent.owner_id = owner.id
    agent.is_private = True
    await druks_db.flush()

    assert (await druks_client.get(calls)).status_code == 404
    assert (await druks_client.get(lines)).status_code == 404


async def test_the_access_warning_counts_a_call_without_naming_a_coworker(
    druks_client, phone_agent, voice
):
    [channel] = phone_agent["channels"]
    await ring(druks_client, CallSid="CA1", From=CALLER, To=channel["name"])

    usage = await druks_client.get(f"/api/agents/{phone_agent['id']}/usage")

    assert usage.json()["conversations"] == [{"account": None}]


async def test_an_agent_number_has_no_bot_to_pair_with(druks_client, phone_agent):
    [channel] = phone_agent["channels"]
    url = f"/api/chat/connections/{channel['connectionId']}"
    assert (await druks_client.post(f"{url}/pairing")).status_code == 404
    assert (await druks_client.post(f"{url}/one-time-code")).status_code == 404


async def test_disconnecting_twilio_removes_the_phone_channel(druks_client, phone_agent):
    response = await druks_client.delete("/api/services/twilio")
    assert response.status_code == 204
    agent = await druks_client.get(f"/api/agents/{phone_agent['id']}")
    assert agent.json()["channels"] == []


async def test_disconnecting_twilio_removes_its_numbers_first(druks_db, druks_client, twilio):
    await Account.get_or_create(druks_db, "op@example.com")
    connection = await link(druks_db)

    response = await druks_client.delete("/api/services/twilio")

    assert response.status_code == 204
    no_url = {"VoiceUrl": "", "VoiceMethod": "POST"}
    assert twilio[-1] == ("POST", "/IncomingPhoneNumbers/PN1.json", no_url)
    await druks_db.refresh(connection)
    assert connection.revoked_reason == "service_disconnected"
    assert not await Twilio.is_connected()


async def test_the_voice_card_refuses_a_model_of_another_vendor(druks_db, druks_client):
    bind_ambient_session(druks_db)

    answer = await druks_client.post(
        "/api/services/voice", json={"model": "gpt-realtime-mini", "key": "sk-voice"}
    )

    assert answer.status_code == 422


async def test_the_voice_card_saves_the_languages_as_codes(druks_db, druks_client):
    bind_ambient_session(druks_db)
    card = {"model": "openai/gpt-realtime-mini", "api_key": "sk-voice"}

    refused = await druks_client.post("/api/services/voice", json={**card, "languages": "Polish"})
    saved = await druks_client.post("/api/services/voice", json={**card, "languages": "pl,en"})

    assert refused.status_code == 422
    assert saved.status_code == 200
    assert (await Voice.get()).identity["languages"] == "pl, en"


async def test_a_call_to_a_linked_number_streams_to_the_calls_server(
    druks_db, druks_client, twilio, voice
):
    connection = await link(druks_db)
    linked_call = {"CallSid": "CA1", "From": CALLER, "To": "+15550100", "CallerCity": ""}
    other_call = {"CallSid": "CA2", "From": CALLER, "To": "+15550111"}

    unsigned_answer = await druks_client.post("/_external/twilio/calls/", data=linked_call)
    stream_answer = await ring(druks_client, **linked_call)
    other_answer = await ring(druks_client, **other_call)

    assert unsigned_answer.status_code == 401
    assert other_answer.text == "<Response><Reject/></Response>"
    [conversation] = await Conversation.list_for_connection(druks_db, connection.id)
    assert (conversation.account_id, conversation.source) == (connection.account_id, "call")
    assert (conversation.user_phone, conversation.thread_id) == (CALLER, "CA1")
    stream_url = re.search(r'<Stream url="([^"]+)"/>', stream_answer.text)[1]
    assert stream_url.startswith("wss://hooks.test/_calls/")
    assert await webhooks.get_call(druks_db, stream_url.rpartition("/")[2]) == conversation


async def test_callers_who_hide_their_number_share_no_history(
    druks_db, druks_client, twilio, voice, helpdesk
):
    await link(druks_db)
    tokens = []
    for call_sid in ("CA1", "CA2"):
        answer = await ring(druks_client, CallSid=call_sid, From="anonymous", To="+15550100")
        tokens.append(re.search(r'/_calls/([^"]+)"', answer.text)[1])
    line = {"action": "line", "sequence": 1, "role": "user", "text": "Is my refund done?"}
    await druks_client.post(CALLS_EVENTS, json={**line, "token": tokens[0]})

    pickup = (await pick_up(druks_client, tokens[1])).json()

    assert (pickup["facts"]["caller"], pickup["facts"]["earlier_lines"]) == ("", [])


async def test_a_pickup_hands_over_the_call_once(druks_db, druks_client, twilio, voice, helpdesk):
    connection = await link(druks_db)
    first_token = webhooks.get_call_token(await call(druks_db, connection, "CA1"))
    for sequence, role, text in [(1, "user", "Is my ticket open?"), (2, "assistant", "It is.")]:
        line = {"action": "line", "sequence": sequence, "role": role, "text": text}
        await druks_client.post(CALLS_EVENTS, json={**line, "token": first_token})
    second_call = await call(druks_db, connection, "CA2")
    token = webhooks.get_call_token(second_call)

    first_pickup = await pick_up(druks_client, token)
    second_pickup = await pick_up(druks_client, token)

    assert first_pickup.status_code == 200
    pickup = first_pickup.json()
    assert pickup["prompt"].startswith("Help with tickets.")
    lines = [(line["role"], line["text"]) for line in pickup["facts"]["earlier_lines"]]
    assert lines == [("user", "Is my ticket open?"), ("assistant", "It is.")]
    assert (pickup["facts"]["caller"], pickup["facts"]["number"]) == (CALLER, "+15550100")
    key = await PersonalAccessToken.authenticate(druks_db, pickup["mcp"]["bearer"])
    tools = ["helpdesk_get_ticket"]
    assert (key.account_id, key.allowed_tools) == (second_call.account_id, tools)
    assert pickup["mcp"]["conversation"] == second_call.id
    assert pickup["voice"] == {
        "model": "openai/gpt-realtime-mini",
        "voice_name": "",
        "transcription_model": "gpt-4o-mini-transcribe",
        "api_key": "sk-voice",
    }
    assert second_pickup.status_code == 409


async def test_a_pickup_needs_a_valid_token_and_twilios_signature(druks_db, druks_client, twilio):
    connection = await link(druks_db)
    conversation = await call(druks_db, connection)
    token = webhooks.get_call_token(conversation)
    claim = f"{conversation.id}.{int(time.time()) - 1}"
    expired = f"{claim}.{webhooks.sign_claim(connection, claim)}"
    forged = f"{token.rpartition('.')[0]}.{webhooks.sign_claim(connection, 'another claim')}"
    unsigned_pickup = {"action": "pickup", "token": token, "signature": "not Twilio's"}

    answers = [
        await pick_up(druks_client, expired),
        await pick_up(druks_client, forged),
        await druks_client.post(CALLS_EVENTS, json=unsigned_pickup),
    ]

    assert [answer.status_code for answer in answers] == [401, 401, 401]


async def test_the_lines_of_a_call_land_in_the_order_they_were_said(druks_db, druks_client, twilio):
    conversation = await call(druks_db, await link(druks_db))
    token = webhooks.get_call_token(conversation)
    # The caller's second sentence reaches Druks before the first.
    lines = [
        (2, "user", "The one from Monday."),
        (1, "user", "Is my ticket open?"),
        (3, "assistant", "It is open."),
        (4, "user", "Thanks, and"),
    ]

    for sequence, role, text in lines:
        line = {"action": "line", "sequence": sequence, "role": role, "text": text}
        await druks_client.post(CALLS_EVENTS, json={**line, "token": token})
    await druks_client.post(CALLS_EVENTS, json={"action": "ended", "token": token})

    await druks_db.refresh(conversation, ["messages"])
    transcript = sorted(conversation.messages, key=attrgetter("source_id"))
    said = [(message.transcript or message.body, message.state) for message in transcript]
    assert said == [
        ("Is my ticket open?", MessageState.REPLIED),
        ("The one from Monday.", MessageState.REPLIED),
        ("It is open.", None),
        ("Thanks, and", MessageState.INTERRUPTED),
    ]
    assert transcript[2].reply_to == transcript[1].id


async def test_an_operator_reads_a_numbers_calls_and_a_calls_transcript(
    druks_db, druks_client, helpdesk, twilio
):
    connection = await link(druks_db)
    earlier_call = await call(druks_db, connection, "CA0")
    conversation = await call(druks_db, connection)
    token = webhooks.get_call_token(conversation)
    await conversation.create_message(druks_db, "[Internal: Run r1 failed.]", is_internal=True)
    for sequence, role, text in [(1, "user", "Is my ticket open?"), (2, "assistant", "It is.")]:
        line = {"action": "line", "sequence": sequence, "role": role, "text": text}
        await druks_client.post(CALLS_EVENTS, json={**line, "token": token})
    number = f"/api/chat/services/twilio/numbers/{connection.id}"

    calls = (await druks_client.get(f"{number}/calls")).json()
    transcript = (await druks_client.get(f"{number}/calls/{conversation.id}")).json()

    assert [(listed["id"], listed["caller"]) for listed in calls] == [
        (conversation.id, CALLER),
        (earlier_call.id, CALLER),
    ]
    assert [(line["role"], line["text"]) for line in transcript] == [
        ("user", "Is my ticket open?"),
        ("assistant", "It is."),
    ]


async def test_a_member_outside_the_apps_team_cannot_read_its_numbers_calls(
    druks_db, druks_client, twilio
):
    await Account.get_or_create(druks_db, "admin@example.com")
    await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    connection = await link(druks_db, app="field_notes")
    conversation = await call(druks_db, connection)
    number = f"/api/chat/services/twilio/numbers/{connection.id}"

    numbers = await druks_client.get("/api/chat/services/twilio/numbers?app=field_notes")
    calls = await druks_client.get(f"{number}/calls")
    lines = await druks_client.get(f"{number}/calls/{conversation.id}")

    assert [numbers.status_code, calls.status_code, lines.status_code] == [403, 403, 403]


async def test_the_numbers_of_an_app_that_is_not_installed_are_not_found(
    druks_db, druks_client, twilio
):
    connection = await link(druks_db)
    number = f"/api/chat/services/twilio/numbers/{connection.id}"

    numbers = await druks_client.get("/api/chat/services/twilio/numbers?app=helpdesk")
    calls = await druks_client.get(f"{number}/calls")

    assert [numbers.status_code, calls.status_code] == [404, 404]


async def test_a_failed_run_from_a_call_waits_for_the_callers_next_call(
    druks_db, druks_client, twilio, voice, helpdesk
):
    connection = await link(druks_db)
    first_call = await call(druks_db, connection, "CA1")
    run = await seed_run(druks_db, kind="test", state="failed")
    run.conversation_id = first_call.id

    assert not await service.report_failure(druks_db, run, failure="The ticket is locked.")

    [outcome] = await first_call.list_pending_messages(druks_db)
    second_call = await call(druks_db, connection, "CA2")
    pickup = (await pick_up(druks_client, webhooks.get_call_token(second_call))).json()

    assert pickup["facts"]["run_outcomes"] == [outcome.body]
    await druks_db.refresh(outcome)
    assert outcome.state == MessageState.REPLIED


async def test_an_operator_answers_a_run_that_a_call_parked(druks_db, twilio):
    conversation = await call(druks_db, await link(druks_db))
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={
            "presentation": "in_app",
            "controls": [{"id": "approve", "note_required": False}],
            "questions": [],
        },
    )
    run.conversation_id = conversation.id
    operator = await Account.get_or_create(druks_db, "op@example.com")

    answer = await validate_in_app_answer(
        druks_db, run, account_id=operator.id, control="approve", answers={}, edits={}, note=""
    )

    assert answer["action"] == "approve"
    # A call runs no turns of its own, so the ask waits for the caller's next call.
    assert not await bot_service.ask_for_answer(druks_db, run)
    [ask] = await conversation.list_pending_messages(druks_db)
    assert run.id in ask.body


async def test_a_caller_hears_only_that_a_run_waits_for_its_approver_s_review(druks_db, twilio):
    conversation = await call(druks_db, await link(druks_db))
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={
            "presentation": "in_app",
            "controls": [{"id": "approve", "note_required": False}],
            "questions": [],
            "approver": "paulo@example.com",
        },
    )
    run.conversation_id = conversation.id

    assert not await bot_service.ask_for_answer(druks_db, run)
    [told] = await conversation.list_pending_messages(druks_db)
    assert told.body == PARKED_FOR_REVIEW_MESSAGE.format(run=run.id)
