import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from dbos import DBOS
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent
from druks.browser import agent_browsers, sessions
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.constants import (
    BROWSER_TOOLS,
    CARD_MESSAGE,
    READ_ONLY_MESSAGE,
    SIGNED_OUT_OWN_CARD_MESSAGE,
)
from druks.browser.enums import BrowserClient, BrowserSessionPayloadFormat, BrowserSessionStatus
from druks.browser.exceptions import (
    BrowserNotAllowedError,
    BrowserOutsideTurnError,
    BrowserScheduleError,
)
from druks.browser.login import LoginWindow
from druks.browser.models import BrowserPermission, StoredBrowserSession
from druks.browser.sessions import BrowserSession
from druks.chat import service as chat_service
from druks.chat.bridge import Bridge
from druks.chat.constants import (
    BROWSER_ALLOWED_MESSAGE,
    BROWSER_SIGNED_IN_MESSAGE,
    CONVERSATION_HEADER,
)
from druks.chat.enums import ConversationKind, MessageState
from druks.chat.models import Conversation, Message
from druks.mcp.exceptions import MissingEndpointError
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.schedules.constants import SCHEDULE_HEADER
from druks.schedules.models import Schedule
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.testing import configure_app_for_test, make_settings
from sqlalchemy import delete, select


class FakeListener:
    def get_port(self):
        return 43988

    def close(self):
        pass


class FakeBrowser:
    id = "browser-host"

    async def forward_local_port(self, remote_port):
        self.forwarded_port = remote_port
        return FakeListener()


@pytest.fixture
def atlas(druks_db, tmp_path, monkeypatch):
    """A session whose borrow records its client and token instead of launching."""
    settings = make_settings(
        tmp_path, urls={"webhook_host": "druks.example", "mcp_url": "http://100.64.0.5/mcp"}
    )
    monkeypatch.setattr("druks.mcp.inbound.get_settings", lambda: settings)
    session = BrowserSession(site="atlas.example", read_only=True)
    session.borrows = []

    @asynccontextmanager
    async def borrow(*, client, token):
        session.borrows.append({"client": client, "token": token, "is_open": True})
        try:
            yield FakeBrowser()
        finally:
            session.borrows[-1]["is_open"] = False

    session._borrow = borrow
    return session


@pytest.fixture
async def account(druks_db):
    return await Account.get_or_create(druks_db, "op@example.com")


@pytest.fixture
def bridge(monkeypatch):
    """The requests that reach the bridge in a browser's box."""
    requests = []

    def answer(request):
        requests.append(request)
        if request.url.path == "/text":
            return httpx.Response(200, json={"text": "Atlas"})
        if request.url.path == "/action":
            return httpx.Response(400, json={"error": "ref e9 not found in snapshot"})
        return httpx.Response(200, json={"tabId": "tab-1", "url": "https://atlas.example/"})

    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    return requests


@pytest.fixture
def bridge_requests(bridge, monkeypatch):
    """The requests that reach the bridge in the borrowed browser's box."""

    @asynccontextmanager
    async def attach(*, host_id):
        assert host_id == "browser-host"
        yield FakeBrowser()

    monkeypatch.setattr(agent_browsers.sandbox_client, "attach", attach)
    return bridge


@pytest.fixture
async def wire(tmp_path, druks_db):
    """Requests to Druks on the test's own loop, as a box sends them."""
    app = configure_app_for_test(settings=make_settings(tmp_path), authenticated=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://druks.example"
    ) as client:
        yield client


async def records() -> list[bytes]:
    return await get_client().keys("agent_browser:*")


async def key_of(druks_db, secret) -> PersonalAccessToken:
    row = await VaultSecret.reload(druks_db, secret.secret_id)
    return await PersonalAccessToken.get_for_prefix(druks_db, row.identity["token_prefix"])


async def bearer_of(druks_db, secret) -> dict[str, str]:
    row = await VaultSecret.reload(druks_db, secret.secret_id)
    return {"Authorization": row.secrets["value"]}


async def test_lend_gives_the_box_a_key_for_the_browser_tools(druks_db, atlas, account):
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
    ) as (server, secret):
        [borrow] = atlas.borrows
        assert borrow["client"] == BrowserClient.PINCHTAB
        assert (server.name, server.url, server.bearer_token_env_var) == (
            "browser",
            "http://100.64.0.5/mcp",
            "MCP_BROWSER_TOKEN",
        )
        assert (secret.name, secret.host) == ("mcp_browser_token", "100.64.0.5")
        key = await key_of(druks_db, secret)
        assert key.allowed_tools == list(BROWSER_TOOLS)
        lent = await AgentBrowser.get_for_key(key.token_prefix)
        assert (lent.host_id, lent.token, lent.tab_id) == ("browser-host", borrow["token"], "")

    await druks_db.refresh(key)
    assert key.status == "revoked"
    assert not await records()
    assert not borrow["is_open"]


async def test_a_cancelled_call_revokes_its_key_and_releases_the_browser(druks_db, atlas, account):
    with pytest.raises(asyncio.CancelledError):
        async with AgentBrowser.lend(
            atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
        ) as (_, secret):
            key = await key_of(druks_db, secret)
            assert await records()
            raise asyncio.CancelledError

    await druks_db.refresh(key)
    assert key.status == "revoked"
    assert not await records()
    assert not atlas.borrows[0]["is_open"]


async def test_lend_needs_an_address_the_box_can_reach(atlas, account, tmp_path, monkeypatch):
    monkeypatch.setattr("druks.mcp.inbound.get_settings", lambda: make_settings(tmp_path))

    with pytest.raises(MissingEndpointError, match="urls.webhook_host"):
        async with AgentBrowser.lend(
            atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
        ):
            pass

    assert not atlas.borrows


async def test_the_tools_drive_the_bridge_on_the_call_s_tab(
    druks_db, atlas, account, bridge_requests, wire
):
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
    ) as (_, secret):
        headers = await bearer_of(druks_db, secret)
        opened = await wire.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        read = await wire.get("/api/browser/text", headers=headers)

    assert opened.status_code == 200
    assert opened.json() == {"tabId": "tab-1", "url": "https://atlas.example/"}
    assert read.json() == {"text": "Atlas"}
    [navigate, text] = bridge_requests
    assert navigate.headers["authorization"] == f"Bearer {atlas.borrows[0]['token']}"
    assert json.loads(navigate.content) == {"url": "https://atlas.example/", "tabId": ""}
    assert text.url.params["tabId"] == "tab-1"


async def test_a_refused_command_reaches_the_agent_with_the_browser_s_reason(
    druks_db, atlas, account, bridge_requests, wire
):
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
    ) as (_, secret):
        refused = await wire.post(
            "/api/browser/action",
            headers=await bearer_of(druks_db, secret),
            json={"kind": "click", "fields": {"ref": "e9"}},
        )

    assert refused.status_code == 400
    assert refused.json()["detail"] == "Browser action failed: ref e9 not found in snapshot"


async def test_a_late_tool_does_not_revive_an_ended_call_s_record(bridge_requests, druks_db):
    lent = AgentBrowser("agent_browser:key-1", "browser-host", "bridge-token")
    await lent.save()
    async with lent.pinchtab() as pinchtab:
        await get_client().delete(lent.record_key)
        await pinchtab.navigate("https://atlas.example/")

    assert not await records()


async def test_the_tools_answer_the_call_s_key_only(
    druks_db, atlas, account, bridge_requests, wire
):
    _, operator_key = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="operator"
    )
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
    ) as (_, secret):
        headers = await bearer_of(druks_db, secret)
        other_tool = await wire.get("/api/usage/summary", headers=headers)
        no_browser = await wire.get(
            "/api/browser/text", headers={"Authorization": f"Bearer {operator_key}"}
        )

    ended = await wire.get("/api/browser/text", headers=headers)

    assert (other_tool.status_code, no_browser.status_code, ended.status_code) == (403, 409, 401)
    assert not bridge_requests


class FakeBox(FakeBrowser):
    """A browser box that Druks provisions for a Chat turn."""

    def __init__(self, host_id):
        self.id = host_id
        self.launch = ""

    async def upload_file(self, *, local, remote, mode=0o600):
        pass

    async def write_secret(self, *, remote, secret, mode=0o600):
        pass

    async def exec(self, command, *, timeout=30.0):
        self.launch = command[2]
        return subprocess.CompletedProcess(command, 0, "", "")

    async def aclose(self):
        pass


class FakeSandboxClient:
    def __init__(self):
        self.boxes = []
        self.egress = []
        self.released = []
        # Set to hold a provision until the test lets it go on.
        self.hold = None
        self.waiting = asyncio.Event()

    async def provision(self, *, provider, template, egress):
        if self.hold:
            self.waiting.set()
            await self.hold.wait()
        self.egress.append(egress)
        self.boxes.append(FakeBox(f"box-{len(self.boxes) + 1}"))
        return self.boxes[-1]

    @asynccontextmanager
    async def attach(self, *, host_id):
        yield next(box for box in self.boxes if box.id == host_id)

    async def release(self, *, host_id):
        self.released.append(host_id)


@pytest.fixture
def boxes(monkeypatch, bridge):
    client = FakeSandboxClient()
    client.requests = bridge
    monkeypatch.setattr(agent_browsers, "sandbox_client", client)
    monkeypatch.setattr(sessions, "sandbox_client", client)
    monkeypatch.setattr(sessions, "get_template_id", AsyncMock(return_value="browser"))
    return client


@pytest.fixture
async def chat(tmp_path, druks_db):
    """Requests to Druks as a person in the web app and as their agent in Chat."""
    settings = make_settings(
        tmp_path,
        identity={"mode": "header", "header": "X-User"},
        urls={"endpoint": "https://druks.example"},
    )
    app = configure_app_for_test(settings=settings, authenticated=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://druks.example"
    ) as client:
        yield client


@pytest.fixture
async def turn(druks_db, account):
    """A running turn of a chat with the person's own agent, and the headers of the
    agent's tool calls: the person's Chat key and the conversation."""
    agent = await Agent.create(
        druks_db,
        owner=account,
        name="Scout",
        description="",
        instructions="",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=True,
    )
    conversation = await Conversation.create(
        druks_db, account_id=account.id, body="Read my feed", agent_id=agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    _, key = await PersonalAccessToken.create(druks_db, account_id=account.id, name="chat")
    await druks_db.commit()
    headers = {"Authorization": f"Bearer {key}", CONVERSATION_HEADER: conversation.id}
    return SimpleNamespace(conversation=conversation, message=message, headers=headers)


async def make_profile(druks_db, account, site="atlas.example", **switches):
    profile = await StoredBrowserSession.create(
        druks_db,
        account=account,
        site=site,
        is_shared=switches.get("is_shared", False),
        is_read_only=switches.get("is_read_only", True),
    )
    await profile.store_payload(b"login", payload_format=BrowserSessionPayloadFormat.PROFILE_DIR)
    await druks_db.commit()
    return profile


async def allow(chat, profile, email, agent_id):
    return await chat.post(
        f"/api/browser-sessions/{profile.id}/permissions",
        headers={"X-User": email},
        json={"agentId": agent_id},
    )


async def test_a_chat_turn_opens_the_page_with_the_person_s_login(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    refused = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/feed"}
    )

    assert refused.status_code == 403
    card = CARD_MESSAGE.format(button="Allow", action="allows it")
    assert refused.json()["detail"] == BrowserNotAllowedError("atlas.example", card).args[0]
    assert not boxes.boxes

    assert (
        await allow(chat, profile, account.username, turn.conversation.agent_id)
    ).status_code == 204
    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/feed"}
    )
    read = await chat.get("/api/browser/text", headers=turn.headers)

    assert (opened.status_code, read.json()) == (200, {"text": "Atlas"})
    assert opened.json()["readOnly"] == READ_ONLY_MESSAGE
    [box] = boxes.boxes
    assert boxes.egress == ["public"]
    assert "DRUKS_BROWSER_READ_ONLY=1" in box.launch
    assert "DRUKS_BROWSER_SITE=atlas.example" in box.launch
    await druks_db.refresh(profile)
    assert profile.last_used_at


async def test_a_login_that_can_act_says_nothing_of_read_only(druks_db, account, turn, boxes, chat):
    profile = await make_profile(druks_db, account, is_read_only=False)
    await allow(chat, profile, account.username, turn.conversation.agent_id)

    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    assert "readOnly" not in opened.json()
    assert "DRUKS_BROWSER_READ_ONLY" not in boxes.boxes[0].launch


async def test_a_turn_keeps_one_browser_for_each_site(druks_db, account, turn, boxes, chat):
    for site in ("atlas.example", "beacon.example"):
        profile = await make_profile(druks_db, account, site)
        await allow(chat, profile, account.username, turn.conversation.agent_id)

    async def navigate(url):
        return await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})

    await navigate("https://atlas.example/")
    await navigate("https://beacon.example/")
    await chat.get("/api/browser/text", headers=turn.headers)
    # A permission removed during the turn leaves the open browser to the turn.
    await druks_db.execute(delete(BrowserPermission))
    await druks_db.commit()
    await navigate("https://www.atlas.example/again")
    await chat.get("/api/browser/text", headers=turn.headers)

    assert [box.id for box in boxes.boxes] == ["box-1", "box-2"]
    tokens = [request.headers["authorization"] for request in boxes.requests]
    atlas, beacon = (token_of(box) for box in boxes.boxes)
    assert tokens == [atlas, beacon, beacon, atlas, atlas]


def token_of(box):
    return f"Bearer {box.launch.split('DRUKS_BROWSER_CLIENT_TOKEN=')[1].split()[0]}"


async def test_a_person_with_no_login_of_their_own_uses_the_shared_one(
    druks_db, account, turn, boxes, chat
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    shared = await make_profile(druks_db, owner, is_shared=True)
    turn.conversation.agent_id = None
    await druks_db.commit()

    allowed = await allow(chat, shared, account.username, None)
    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    listed = await chat.get("/api/browser-sessions", headers={"X-User": owner.username})

    assert (allowed.status_code, opened.status_code) == (204, 200)
    [entry] = [entry for entry in listed.json() if entry.get("id") == shared.id]
    assert entry["agents"] == []


async def test_a_stale_login_of_the_person_s_own_comes_before_a_shared_one(
    druks_db, account, turn, boxes, chat
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    await make_profile(druks_db, owner, is_shared=True)
    own = await make_profile(druks_db, account)
    await own.mark_stale()
    await druks_db.commit()

    refused = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    assert refused.status_code == 409
    assert refused.json()["detail"].startswith("The login for atlas.example is signed out.")
    assert not boxes.boxes


async def test_only_a_person_s_agent_in_a_running_turn_gets_a_browser(
    druks_db, account, turn, boxes, chat
):
    # A login that the agent may use, so each refusal comes from where the call stands.
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)

    async def navigate(headers):
        response = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        return response

    _, bot_key = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="bot", allowed_tools=["chat_ask"]
    )
    schedule = await Schedule.create(
        druks_db,
        account=account,
        conversation_id=turn.conversation.id,
        tool="chat_run_task",
        arguments={"task": "Read my feed"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    # A chat whose message waits: no turn runs in it.
    waiting = await Conversation.create(druks_db, account_id=account.id, body="Later")
    await druks_db.commit()
    no_turn = BrowserOutsideTurnError().args[0]

    bot = await navigate({**turn.headers, "Authorization": f"Bearer {bot_key}"})
    scheduled = await navigate({**turn.headers, SCHEDULE_HEADER: schedule.id})
    no_running_turn = await navigate({**turn.headers, CONVERSATION_HEADER: waiting.id})
    no_chat = await navigate({"Authorization": turn.headers["Authorization"]})
    turn.conversation.kind = ConversationKind.PREVIEW
    await druks_db.commit()
    try_it = await navigate(turn.headers)

    assert (bot.status_code, try_it.status_code) == (403, 404)
    assert scheduled.json()["detail"] == BrowserScheduleError().args[0]
    assert no_running_turn.json()["detail"] == no_turn
    assert no_chat.json()["detail"] == no_turn
    assert not boxes.boxes


async def test_the_key_of_an_agent_call_cannot_report_a_signed_out_login(druks_db, account, chat):
    _, key = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="browser", allowed_tools=list(BROWSER_TOOLS)
    )
    await druks_db.commit()

    reported = await chat.post("/api/browser/sign-in", headers={"Authorization": f"Bearer {key}"})

    assert reported.status_code == 403


async def test_a_signed_out_login_of_the_person_s_own_turns_stale(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    reported = await chat.post("/api/browser/sign-in", headers=turn.headers)
    after = await chat.get("/api/browser/text", headers=turn.headers)

    assert reported.json() == {"result": SIGNED_OUT_OWN_CARD_MESSAGE.format(site="atlas.example")}
    await druks_db.refresh(profile)
    assert profile.status == BrowserSessionStatus.STALE
    assert boxes.released == ["box-1"]
    assert after.status_code == 409
    assert not await records()


async def test_a_signed_out_shared_login_tells_its_owner_once_a_day(
    druks_db, account, turn, boxes, chat
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    shared = await make_profile(druks_db, owner, is_shared=True)
    await allow(chat, shared, account.username, turn.conversation.agent_id)

    for _ in range(2):
        await chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )
        reported = await chat.post("/api/browser/sign-in", headers=turn.headers)
        assert reported.status_code == 200

    await druks_db.refresh(shared)
    assert shared.status == BrowserSessionStatus.READY
    [notification] = await Notification.list_for_account(druks_db, owner.id)
    assert "atlas.example" in notification.body
    assert account.username not in notification.body


async def test_only_the_person_in_the_web_app_allows_an_agent(druks_db, account, turn, chat):
    other = await Account.get_or_create(druks_db, "other@example.com")
    private = await make_profile(druks_db, other)
    shared = await make_profile(druks_db, other, "beacon.example", is_shared=True)
    hidden = await Agent.create(
        druks_db,
        owner=other,
        name="Hidden",
        description="",
        instructions="",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=True,
    )
    await druks_db.commit()
    by_key = await chat.post(
        f"/api/browser-sessions/{shared.id}/permissions",
        headers={"Authorization": turn.headers["Authorization"]},
        json={"agentId": None},
    )

    assert by_key.status_code == 401
    assert (await allow(chat, private, account.username, None)).status_code == 404
    assert (await allow(chat, shared, account.username, hidden.id)).status_code == 404

    assert (await allow(chat, shared, account.username, None)).status_code == 204
    found = await chat.get(
        "/api/browser-sessions/lookup?host=www.beacon.example", headers={"X-User": account.username}
    )
    [permission] = found.json()["agents"]
    assert permission["agentId"] is None
    removed = await chat.delete(
        f"/api/browser-sessions/{shared.id}/permissions/{permission['id']}",
        headers={"X-User": account.username},
    )
    found = await chat.get(
        "/api/browser-sessions/lookup?host=beacon.example", headers={"X-User": account.username}
    )

    assert removed.status_code == 204
    assert found.json()["agents"] == []


async def test_a_turn_that_ends_while_its_browser_starts_leaves_no_browser(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    boxes.hold = asyncio.Event()

    opening = asyncio.create_task(
        chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )
    )
    await boxes.waiting.wait()
    # The turn ends as a turn end does: its final state commits, then its browsers close.
    ended = await turn.conversation.end_turn(druks_db, MessageState.REPLIED)
    await druks_db.commit()
    await AgentBrowser.close_for_messages(turn.conversation.id, ended)
    boxes.hold.set()
    opened = await opening

    assert opened.status_code == 409
    assert boxes.released == ["box-1"]
    assert not await records()


async def test_a_turn_sent_back_to_pending_while_its_browser_starts_leaves_no_browser(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    boxes.hold = asyncio.Event()

    opening = asyncio.create_task(
        chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )
    )
    await boxes.waiting.wait()
    # The bridge never got the prompt: the turn's message goes back to pending.
    ended = await turn.conversation.end_turn(druks_db, MessageState.PENDING)
    await druks_db.commit()
    await AgentBrowser.close_for_messages(turn.conversation.id, ended)
    boxes.hold.set()
    opened = await opening

    assert opened.status_code == 409
    assert boxes.released == ["box-1"]
    assert not await records()


async def test_a_turn_end_waits_for_a_browser_that_its_turn_is_recording(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    recording, recorded = asyncio.Event(), asyncio.Event()
    save = AgentBrowser.save

    async def held_save(browser):
        recording.set()
        await recorded.wait()
        await save(browser)

    monkeypatch.setattr(AgentBrowser, "save", held_save)
    opening = asyncio.create_task(
        chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )
    )
    await recording.wait()
    ended = await turn.conversation.end_turn(druks_db, MessageState.REPLIED)
    await druks_db.commit()
    ending = asyncio.create_task(AgentBrowser.close_for_messages(turn.conversation.id, ended))
    await asyncio.sleep(0.1)
    recorded.set()
    await asyncio.gather(opening, ending)

    assert boxes.released == ["box-1"]
    assert not await records()


async def test_a_chat_in_a_channel_gets_the_link(druks_db, account, turn, boxes, chat):
    profile = await make_profile(druks_db, account)
    turn.conversation.source = "whatsapp"
    await druks_db.commit()
    link = (
        "https://druks.example/settings/connections?tab=browser&site=atlas.example"
        f"&agent={turn.conversation.agent_id}"
    )

    refused = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    reported = await chat.post("/api/browser/sign-in", headers=turn.headers)

    assert refused.json()["detail"] == (
        "You are not allowed yet to use the person's login for atlas.example. Give the person "
        f"this link to allow it: {link}. Then end your turn. The person asks again after they "
        "allow it."
    )
    assert f"Give the person this link to sign in again: {link}." in reported.json()["result"]


async def test_a_chat_in_a_channel_gets_the_place_when_druks_has_no_address(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    await make_profile(druks_db, account)
    turn.conversation.source = "whatsapp"
    await druks_db.commit()
    monkeypatch.setattr(get_settings().urls, "endpoint", "")

    refused = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    assert refused.json()["detail"] == (
        "You are not allowed yet to use the person's login for atlas.example. Tell the person "
        "to open Settings → Connections → Browser to allow it. Then end your turn. The person "
        "asks again after they allow it."
    )


def navigate_calls(url: str, status: str = "failed") -> dict[str, dict]:
    """A browser_navigate call of a reply, as the adapter of each harness reports it."""
    return {
        "claude": {
            "toolCallId": "navigate",
            "status": status,
            "_meta": {"claudeCode": {"toolName": "mcp__druks__browser_navigate"}},
            "rawInput": {"url": url},
            "textOffset": 0,
        },
        "codex": {
            "toolCallId": "navigate",
            "status": status,
            "_meta": {"is_mcp_tool_call": True},
            "rawInput": {"server": "druks", "tool": "browser_navigate", "arguments": {"url": url}},
            "textOffset": 0,
        },
        "opencode": {
            "toolCallId": "navigate",
            "status": status,
            "title": "druks_browser_navigate",
            "rawInput": {"url": url},
            "textOffset": 0,
        },
    }


async def finish(druks_db, monkeypatch, turn, calls, *, harness="claude", status="replied"):
    """End the turn with a reply that made ``calls``, and return the reply."""
    monkeypatch.setattr(Bridge, "reply", AsyncMock(return_value=("I need a login.", calls)))
    await chat_service.finish_turn(
        druks_db,
        turn.conversation,
        turn.message,
        Bridge(None),
        {
            "status": status,
            "harness": harness,
            "archivePath": "",
            "cost": 0,
            "costBefore": 0,
            "usage": {},
        },
    )
    return await druks_db.scalar(select(Message).where(Message.reply_to == turn.message.id))


async def read_card(chat, email, reply) -> dict:
    page = await chat.get(f"/api/chat/pages/browser/{reply.id}", headers={"X-User": email})
    assert page.status_code == 200, page.text
    [card] = page.json()["blocks"]
    return {
        "text": card["description"],
        "buttons": [control["label"] for control in card["controls"]],
    }


async def click(chat, email, reply):
    return await chat.post(f"/api/chat/messages/{reply.id}/browser-card", headers={"X-User": email})


@pytest.fixture
def started(monkeypatch):
    """The turns that Druks starts."""
    start = AsyncMock()
    monkeypatch.setattr(DBOS, "start_workflow_async", start)
    return start


@pytest.mark.parametrize("harness", ["claude", "codex", "opencode"])
async def test_a_reply_whose_agent_may_not_use_the_login_shows_the_card(
    druks_db, account, turn, chat, monkeypatch, harness
):
    await make_profile(druks_db, account)

    reply = await finish(
        druks_db,
        monkeypatch,
        turn,
        [navigate_calls("https://www.atlas.example/feed")[harness]],
        harness=harness,
    )

    assert reply.shown_page == f"/chat/browser/{reply.id}"
    assert await read_card(chat, account.username, reply) == {
        "text": "Scout wants to use your login for atlas.example.",
        "buttons": ["Not now", "Allow"],
    }


async def test_a_reply_with_no_login_for_the_site_asks_to_sign_in(
    druks_db, account, turn, chat, monkeypatch
):
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://www.atlas.example/")["claude"]]
    )

    assert await read_card(chat, account.username, reply) == {
        "text": "Scout wants to use your login for atlas.example.",
        "buttons": ["Not now", "Sign in"],
    }


@pytest.mark.parametrize("case", ["allowed", "stopped", "channel", "schedule", "file"])
async def test_a_reply_shows_no_card_when_the_person_has_nothing_to_answer(
    druks_db, account, turn, chat, monkeypatch, case
):
    profile = await make_profile(druks_db, account)
    url, status = "https://atlas.example/", "replied"
    if case == "allowed":
        await allow(chat, profile, account.username, turn.conversation.agent_id)
    elif case == "stopped":
        status = "cancelled"
    elif case == "channel":
        turn.conversation.source = "whatsapp"
    elif case == "schedule":
        turn.conversation.kind = ConversationKind.SCHEDULE
    else:
        url = "file://atlas.example/etc/passwd"
    await druks_db.commit()

    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls(url)["claude"]], status=status
    )

    assert not reply.shown_page


async def test_set_up_druks_shows_its_tools_card_before_the_browser_card(
    druks_db, account, monkeypatch
):
    onboarding = await Conversation.create_onboarding(druks_db, account_id=account.id)
    message = await onboarding.create_message(druks_db, "Set up Software Factory")
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    connect = {
        "toolCallId": "connect",
        "_meta": {"claudeCode": {"toolName": "mcp__druks__chat_connect"}},
        "rawInput": {"services": [{"slug": "github", "is_required": True, "purpose": "Code."}]},
        "textOffset": 0,
    }
    turn = SimpleNamespace(conversation=onboarding, message=message)

    reply = await finish(
        druks_db,
        monkeypatch,
        turn,
        [connect, navigate_calls("https://atlas.example/")["claude"]],
    )

    assert reply.shown_page == f"/chat/tools/{reply.id}"


async def test_a_login_that_the_agent_reports_signed_out_asks_to_sign_in_again(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    await allow(chat, profile, account.username, turn.conversation.agent_id)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    await chat.post("/api/browser/sign-in", headers=turn.headers)
    # The turn's end reads the login that the request of the agent marked.
    await druks_db.refresh(profile)

    reply = await finish(
        druks_db,
        monkeypatch,
        turn,
        [navigate_calls("https://atlas.example/", status="completed")["claude"]],
    )

    assert (await read_card(chat, account.username, reply))["buttons"] == ["Not now", "Sign in"]


async def test_allow_lets_the_agent_go_on(druks_db, account, turn, chat, monkeypatch, started):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )

    allowed = await click(chat, account.username, reply)
    again = await click(chat, account.username, reply)

    assert (allowed.status_code, allowed.json()) == (200, None)
    assert again.status_code == 409
    assert await BrowserPermission.exists(
        druks_db, account=account, profile_id=profile.id, agent_id=turn.conversation.agent_id
    )
    newest = await druks_db.scalar(
        select(Message)
        .where(Message.conversation_id == turn.conversation.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
    )
    assert (newest.body, newest.is_internal) == (
        BROWSER_ALLOWED_MESSAGE.format(site="atlas.example"),
        True,
    )
    started.assert_awaited_once_with(chat_service.deliver, turn.conversation.id)
    assert await read_card(chat, account.username, reply) == {
        "text": "Scout can use your login for atlas.example.",
        "buttons": [],
    }


async def test_sign_in_makes_the_person_s_profile_and_opens_its_window(
    druks_db, account, turn, chat, monkeypatch, started
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    shared = await make_profile(druks_db, owner, is_shared=True)
    await shared.mark_stale()
    await druks_db.commit()
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )

    first = await click(chat, account.username, reply)
    second = await click(chat, account.username, reply)
    await turn.conversation.create_message(druks_db, "Never mind")
    await druks_db.commit()

    own = await StoredBrowserSession.lookup(druks_db, account_id=account.id, host="atlas.example")
    window = f"https://druks.example/browser-sessions/{own.id}/login?message={reply.id}"
    assert first.json() == second.json() == {"url": window}
    assert (own.account_id, own.is_shared, own.is_read_only) == (account.id, False, True)
    assert await BrowserPermission.exists(
        druks_db, account=account, profile_id=own.id, agent_id=turn.conversation.agent_id
    )
    started.assert_not_awaited()
    assert (await read_card(chat, account.username, reply))["buttons"] == []


async def test_sign_in_opens_the_window_at_the_host_of_the_click_when_druks_has_no_address(
    druks_db, account, turn, chat, monkeypatch, started
):
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )
    monkeypatch.setattr(get_settings().urls, "endpoint", "")

    answer = await chat.post(
        f"/api/chat/messages/{reply.id}/browser-card",
        headers={"X-User": account.username, "Host": "druks.test:8001"},
    )

    own = await StoredBrowserSession.lookup(druks_db, account_id=account.id, host="atlas.example")
    assert answer.json() == {
        "url": f"https://druks.test:8001/browser-sessions/{own.id}/login?message={reply.id}"
    }


async def test_only_the_person_of_the_chat_answers_a_card_that_the_chat_shows(
    druks_db, account, turn, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )

    by_key = await chat.post(
        f"/api/chat/messages/{reply.id}/browser-card",
        headers={"Authorization": turn.headers["Authorization"]},
    )
    by_other = await click(chat, "other@example.com", reply)
    on_a_message_with_no_card = await click(chat, account.username, turn.message)

    assert (by_key.status_code, by_other.status_code) == (401, 404)
    assert on_a_message_with_no_card.status_code == 404
    assert not await BrowserPermission.exists(
        druks_db, account=account, profile_id=profile.id, agent_id=turn.conversation.agent_id
    )


async def test_an_agent_that_turned_private_gets_no_login_from_its_card(
    druks_db, account, turn, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )
    other = await Account.get_or_create(druks_db, "other@example.com")
    turn.conversation.agent.owner_id = other.id
    await druks_db.commit()

    clicked = await click(chat, account.username, reply)

    assert clicked.status_code == 404
    assert (await read_card(chat, account.username, reply))["buttons"] == []
    assert not await BrowserPermission.exists(
        druks_db, account=account, profile_id=profile.id, agent_id=turn.conversation.agent_id
    )


@pytest.fixture
def saved_window(monkeypatch):
    """A sign-in window whose save stores nothing, as no browser runs."""
    monkeypatch.setattr(
        LoginWindow, "get_for_profile", AsyncMock(return_value=SimpleNamespace(save=AsyncMock()))
    )


async def save(chat, email, profile, message_id):
    return await chat.post(
        f"/api/browser-sessions/{profile.id}/login-window/save",
        headers={"X-User": email},
        json={"messageId": message_id} if message_id else None,
    )


async def test_the_save_of_a_card_s_sign_in_lets_the_agent_go_on(
    druks_db, account, turn, chat, monkeypatch, started, saved_window
):
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )
    await click(chat, account.username, reply)
    own = await StoredBrowserSession.lookup(druks_db, account_id=account.id, host="atlas.example")

    saved = await save(chat, account.username, own, reply.id)

    assert saved.status_code == 204
    started.assert_awaited_once_with(chat_service.deliver, turn.conversation.id)
    newest = await druks_db.scalar(
        select(Message.body)
        .where(Message.conversation_id == turn.conversation.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
    )
    assert newest == BROWSER_SIGNED_IN_MESSAGE.format(site="atlas.example")


async def test_a_save_lets_no_agent_go_on_for_another_site_or_a_later_message(
    druks_db, account, turn, chat, monkeypatch, started, saved_window
):
    reply = await finish(
        druks_db, monkeypatch, turn, [navigate_calls("https://atlas.example/")["claude"]]
    )
    await click(chat, account.username, reply)
    own = await StoredBrowserSession.lookup(druks_db, account_id=account.id, host="atlas.example")
    other_site = await make_profile(druks_db, account, "beacon.example")

    answers = [
        await save(chat, account.username, own, None),
        await save(chat, account.username, other_site, reply.id),
    ]
    await turn.conversation.create_message(druks_db, "Never mind")
    await druks_db.commit()
    answers.append(await save(chat, account.username, own, reply.id))

    assert [answer.status_code for answer in answers] == [204, 204, 204]
    started.assert_not_awaited()
