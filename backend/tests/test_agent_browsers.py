import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import connect_provider, make_agent_result
from dbos import DBOS
from drukbox_sdk.exceptions import SandboxNotFoundError
from druks.accounts.context import current_schedule_id
from druks.accounts.enums import AccountKind, Role
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent
from druks.apps import loader
from druks.browser import agent_browsers, routes, sessions
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.constants import (
    BROWSER_TOOLS,
    CARD_MESSAGE,
    CHAT_BROWSER_IDLE_SECONDS,
    CHAT_BROWSER_LEASE_SECONDS,
    HAS_PROFILE_MESSAGE,
    NAVIGATE_TOOL,
    NO_PROFILE_MESSAGE,
    NOT_SIGNED_IN_MESSAGE,
    READ_ONLY_MESSAGE,
    READ_ONLY_NEIGHBOR_MESSAGE,
    SIGN_IN_TOOL,
    SIGNED_OUT_NOTICE_KEY_PREFIX,
    SIGNED_OUT_OWN_MESSAGE,
)
from druks.browser.enums import BrowserClient, BrowserSessionStatus
from druks.browser.exceptions import (
    AgentBrowserGoneError,
    BrowserNotAllowedError,
    BrowserOutsideTurnError,
    BrowserScheduleError,
)
from druks.browser.login import LoginWindow
from druks.browser.models import (
    BrowserEntry,
    BrowserPermission,
    BrowserProfile,
    BrowserRecording,
    BrowserState,
)
from druks.browser.sessions import BrowserSession
from druks.chat import service as chat_service
from druks.chat.bridge import Bridge
from druks.chat.constants import BROWSER_ALLOWED_MESSAGE, CONVERSATION_HEADER
from druks.chat.enums import ConversationKind, MessageState
from druks.chat.models import Conversation, Message
from druks.db import AutocommitSession, db_session
from druks.durable.dbos_state import workflow_status
from druks.durable.models import Run
from druks.harnesses.providers import AnthropicProvider
from druks.mcp.exceptions import MissingEndpointError
from druks.notifications.constants import PERSON_ONLY_MESSAGE
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import get_instruction, get_workflow
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.testing import configure_app_for_test, make_settings, seed_call, seed_run
from druks.user_settings.models import SettingsOverride
from druks.workflows import current_workflow
from sqlalchemy import delete, select, update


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
def borrow_recorder(druks_db, tmp_path, monkeypatch):
    """Make the borrow of a session record its client and token instead of launching."""
    settings = make_settings(
        tmp_path, urls={"webhook_host": "druks.example", "mcp_url": "http://100.64.0.5/mcp"}
    )
    monkeypatch.setattr("druks.mcp.inbound.get_settings", lambda: settings)
    return record_borrows


def record_borrows(session: BrowserSession) -> BrowserSession:
    session.borrows = []

    @asynccontextmanager
    async def borrow(*, client, token, is_recorded, workflow):
        assert is_recorded
        session.borrows.append(
            {"client": client, "token": token, "is_open": True, "session": db_session()}
        )
        try:
            yield FakeBrowser(), None
        finally:
            session.borrows[-1]["is_open"] = False

    session._borrow = borrow
    return session


@pytest.fixture
def atlas(borrow_recorder):
    return borrow_recorder(BrowserSession(site="atlas.example", read_only=True))


@pytest.fixture
async def account(druks_db):
    return await Account.get_or_create(druks_db, "op@example.com")


@pytest.fixture
def recorder():
    """The next recordings from a browser's box, which fails without one. Druks asks for one
    after each step."""
    return []


@pytest.fixture
def bridge(monkeypatch, recorder):
    """The requests that reach the bridge in a browser's box, which has no tab yet."""
    requests = []

    def answer(request):
        if request.url.path == "/recording":
            return httpx.Response(200, json=recorder.pop(0)) if recorder else httpx.Response(503)
        if request.url.path == "/screenshot":
            return httpx.Response(200, content=b"last")
        requests.append(request)
        if request.url.path == "/snapshot":
            return httpx.Response(200, text='e1:textbox "Email" val="secret" *\n')
        if request.url.path == "/evaluate":
            return httpx.Response(409, json={"error": "no current tab"})
        if request.url.path == "/text":
            return httpx.Response(200, json={"text": "Atlas"})
        if request.url.path == "/action":
            if json.loads(request.content)["kind"] == "click":
                return httpx.Response(400, json={"error": "ref e9 not found in snapshot"})
            return httpx.Response(200, json={"success": True, "result": {}, "route": "type"})
        url = json.loads(request.content)["url"]
        return httpx.Response(200, json={"tabId": "tab-1", "url": url})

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
    """The records of the open browsers. The key that names the browser of the last page
    is not one of them."""
    keys = await get_client().keys("agent_browser:*")
    return [key for key in keys if not key.endswith(b":last")]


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
        assert (lent.host_id, lent.token) == ("browser-host", borrow["token"])

    await druks_db.refresh(key)
    assert key.status == "revoked"
    assert not await records()
    assert not borrow["is_open"]
    assert not await druks_db.scalar(select(BrowserRecording.id))


async def test_lend_gives_the_borrow_the_session_of_a_step(atlas, account):
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id="call-1"
    ):
        pass

    assert isinstance(atlas.borrows[0]["session"], AutocommitSession)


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
    druks_db, atlas, account, bridge_requests, wire, caplog
):
    run = await seed_run(druks_db, kind="chat.run_task", account_id=account.id)
    call = await seed_call(druks_db, run, "read")
    async with AgentBrowser.lend(
        atlas, BrowserClient.PINCHTAB, account_id=account.id, call_id=call.id
    ) as (_, secret):
        headers = await bearer_of(druks_db, secret)
        opened = await wire.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        read = await wire.get("/api/browser/text", headers=headers)

    assert "the recorder in sandbox host browser-host failed" in caplog.text
    assert await druks_db.scalar(select(BrowserRecording.agent_call_id)) == call.id
    assert opened.status_code == 200
    assert opened.json() == {"tabId": "tab-1", "url": "https://atlas.example/"}
    assert read.json() == {"text": "Atlas"}
    [_, navigate, text] = bridge_requests
    assert navigate.headers["authorization"] == f"Bearer {atlas.borrows[0]['token']}"
    assert json.loads(navigate.content) == {"url": "https://atlas.example/", "newTab": True}
    # The bridge keeps one tab for each caller.
    assert navigate.headers["x-agent-id"] == text.headers["x-agent-id"]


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


def make_state(cookies) -> bytes:
    """The storage state of a browser that holds ``cookies``, each as its domain and its
    value."""
    cookies = [
        {"name": "session", "value": value, "domain": domain, "path": "/"}
        for domain, value in cookies
    ]
    return json.dumps({"cookies": cookies, "origins": []}).encode()


async def read_login(druks_db, profile) -> list[str]:
    """The values of the cookies of the login that the profile keeps."""
    state = json.loads(await BrowserState.read(druks_db, [profile]))
    return [cookie["value"] for cookie in state["cookies"]]


class FakeBox(FakeBrowser):
    """A browser box that Druks provisions for an agent."""

    def __init__(self, host_id):
        self.id = host_id
        self.launch = ""
        self.files = {}
        # The cookies that the browser holds, each as its domain and its value.
        self.cookies = []
        # Each login that the open browser got: its cookies, and the site when the login
        # is read only.
        self.added_logins = []
        self.export_count = 0

    def take_cookies(self, name):
        """The cookies of the state file ``name``, which the browser takes and deletes."""
        state = json.loads(self.files.pop(f"/work/session/{name}", b'{"cookies": []}'))
        cookies = [(cookie["domain"], cookie["value"]) for cookie in state["cookies"]]
        self.cookies += cookies
        return cookies

    async def upload_file(self, *, local, remote, mode=0o600):
        self.files[remote] = local.read_bytes()

    async def write_secret(self, *, remote, secret, mode=0o600):
        self.files[remote] = secret.encode()

    async def exec(self, command, *, timeout=30.0):
        if command[0] == "sh":
            self.launch = command[2]
            self.take_cookies("state.json")
        elif command[:2] == ["/work/session/session-state", "add"]:
            self.added_logins.append((self.take_cookies("add.json"), command[2:]))
        elif command[:2] == ["/work/session/session-state", "export"]:
            self.export_count += 1
            # The browser changed each cookie that it holds.
            self.files["/work/session/out/state.json"] = make_state(
                [(domain, self.id) for domain, _ in self.cookies]
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    async def download(self, *, remote, local):
        local.write_bytes(self.files[remote])

    async def aclose(self):
        pass


class FakeSandboxClient:
    def __init__(self):
        self.boxes = []
        self.egress = []
        self.leases = []
        self.renewed = []
        self.released = []

    async def provision(self, *, machine, template, egress, lease_seconds):
        self.egress.append(egress)
        self.leases.append(lease_seconds)
        self.boxes.append(FakeBox(f"box-{len(self.boxes) + 1}"))
        return self.boxes[-1]

    async def set_expiry(self, *, host_id, expires_at):
        if host_id in self.released:
            raise SandboxNotFoundError
        self.renewed.append((host_id, expires_at))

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


async def make_profile(
    druks_db, account, site="atlas.example", *, is_read_only=True, value="login"
):
    """A signed-in profile of the account. With no account, the shared profile of the
    site. Its login is one cookie with ``value``."""
    profile = await BrowserProfile.create(
        druks_db, account=account, site=site, is_read_only=is_read_only
    )
    await profile.save_login(make_state([(site, value)]))
    await druks_db.commit()
    return profile


async def allow(druks_db, turn, profile):
    """Give the agent of the turn's chat the profile, as Allow on the card does."""
    await BrowserPermission.allow(
        druks_db, conversation_id=turn.conversation.id, profile_id=profile.id
    )
    await druks_db.commit()


async def read_permissions(chat, email, profile) -> list[dict]:
    """The permissions that the person's list shows on the profile."""
    listed = await chat.get("/api/browsers/profiles", headers={"X-User": email})
    [entry] = [entry for entry in listed.json() if entry["id"] == profile.id]
    return entry["permissions"]


@pytest.fixture
async def news(druks_db, account):
    return await seed_run(druks_db, kind="read-the-news", account_id=account.id)


@pytest.fixture
async def browser_step(druks_db, manifests, chat, direct_steps, monkeypatch):
    for name in ("read-the-news", "read-the-updates"):
        (manifests / f"{name}.yaml").write_text(
            f"""
apiVersion: druks/v1
kind: Workflow
name: {name}
runs:
  onDemand: true
instructions:
  - name: read
    prompt: Read the news.
    outputs:
      - name: summary
        type: text
steps:
  - name: read
    instruction: read
"""
        )
    loader.load_installed_apps()
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}})

    async def run_step(run, read, *, is_unattended=False):
        workflow = get_workflow(run.kind)()
        workflow._workflow_id = run.id
        workflow.account = run.account
        workflow.account_id = run.account_id
        workflow._is_unattended = is_unattended

        @asynccontextmanager
        async def workspace(*, refs, **kwargs):
            secret = next(ref for ref in refs if ref.name == "mcp_browser_token")
            headers = await bearer_of(druks_db, secret)
            yield SimpleNamespace(
                host_id=run.id,
                host=SimpleNamespace(),
                is_ready=True,
                run_agent=partial(read, headers),
            )

        monkeypatch.setattr(workflow, "_workspace", workspace)
        token = current_workflow.set(workflow)
        try:
            return await get_instruction(f"{run.kind}.read")(step="read")
        finally:
            current_workflow.reset(token)

    return run_step


async def test_one_allow_opens_a_signed_in_page_and_a_public_page_in_one_step(
    druks_db, browser_step, news, account, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account, "linkedin.com")
    await make_profile(druks_db, account)
    asks = []

    async def answer(*args, **kwargs):
        await druks_db.refresh(news)
        asks.append(news.input_request)
        return {"action": "continue"}

    async def read(headers, **kwargs):
        page = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://www.linkedin.com/feed"}
        )
        if not asks:
            assert "end your turn" in page.json()["result"].lower()
            assert not boxes.boxes
            return make_agent_result({})
        assert page.json()["readOnly"] == READ_ONLY_MESSAGE
        public_page = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://news.example/"}
        )
        assert public_page.json()["url"] == "https://news.example/"
        return make_agent_result({"summary": "News"})

    monkeypatch.setattr(DBOS, "recv_async", answer)

    assert await browser_step(news, read) == {"summary": "News"}

    [ask] = asks
    assert (ask["allows"], ask["controls"][0]["label"]) == (profile.id, "Allow")
    await druks_db.refresh(profile)
    assert profile.workflows == ["read-the-news"]
    [box] = boxes.boxes
    assert boxes.egress == ["public"]
    assert "DRUKS_BROWSER_SITE='*'" in box.launch
    assert box.cookies == [("linkedin.com", "login")]
    assert not box.export_count
    assert boxes.released == [box.id]


async def test_only_the_signed_in_person_allows_a_workflow_on_their_profile(
    druks_db, browser_step, news, account, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account, "linkedin.com")
    _, key = await PersonalAccessToken.create(druks_db, account_id=account.id, name="agent")
    await druks_db.commit()
    replies = []

    async def keep(self, **reply):
        replies.append(reply)
        return True

    async def answer(*args, **kwargs):
        await druks_db.refresh(news)
        address = f"/api/gates/{news.id}/answer"
        allow = {"parkedAt": news.input_requested_at.isoformat(), "control": "continue"}
        with_key = await chat.post(address, headers={"Authorization": f"Bearer {key}"}, json=allow)
        assert (with_key.status_code, with_key.json()) == (
            403,
            {
                "code": "GATE_ANSWER_NOT_ALLOWED",
                "message": (
                    f"{PERSON_ONLY_MESSAGE} The address of the page: "
                    f"https://druks.example/runs/{news.id}"
                ),
                "retryable": False,
            },
        )
        await druks_db.refresh(profile)
        assert (replies, profile.workflows) == ([], [])
        signed_in = await chat.post(address, headers={"X-User": account.username}, json=allow)
        assert signed_in.json()["result"] == "answered"
        return replies[0]

    async def read(headers, **kwargs):
        await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://www.linkedin.com/feed"}
        )
        return make_agent_result({"summary": "News"} if replies else {})

    monkeypatch.setattr(Run, "resume", keep)
    monkeypatch.setattr(DBOS, "recv_async", answer)

    assert await browser_step(news, read) == {"summary": "News"}

    await druks_db.refresh(profile)
    assert profile.workflows == ["read-the-news"]


async def test_a_step_with_browser_tools_that_opens_no_page_starts_no_browser(
    browser_step, news, boxes
):
    async def read(headers, *, mcp_servers, **kwargs):
        [server] = mcp_servers
        assert server.name == "browser"
        return make_agent_result({"summary": "No news"})

    await browser_step(news, read)

    assert not boxes.boxes
    assert not await records()


async def test_two_workflows_share_a_login_and_the_last_step_saves_its_state(
    druks_db, browser_step, news, account, boxes, chat
):
    profile = await make_profile(druks_db, account, is_read_only=False)
    updates = await seed_run(druks_db, kind="read-the-updates", account_id=account.id)
    await profile.allow(news.kind)
    await profile.allow(updates.kind)

    async def read(headers, *, agent, **kwargs):
        opened = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert opened.status_code == 200
        if agent == "read-the-news.read":
            assert await browser_step(updates, read) == {"summary": "read-the-updates.read"}
            assert await read_login(druks_db, profile) == [boxes.boxes[1].id]
        else:
            assert len(boxes.boxes) == 2
            assert not boxes.released
        return make_agent_result({"summary": agent})

    assert await browser_step(news, read) == {"summary": "read-the-news.read"}

    first_box, second_box = boxes.boxes
    for box in boxes.boxes:
        assert box.cookies == [("atlas.example", "login")]
        assert box.export_count == 1
    assert await read_login(druks_db, profile) == [first_box.id]
    assert boxes.released == [second_box.id, first_box.id]


async def test_a_step_of_a_person_opens_a_shared_login_in_a_browser_of_its_own(
    druks_db, browser_step, news, account, boxes, chat
):
    own_profile = await make_profile(druks_db, account, is_read_only=False)
    shared_profile = await make_profile(druks_db, None, "ledger.example", is_read_only=False)
    await own_profile.allow(news.kind)

    async def read(headers, **kwargs):
        for site in ("atlas.example", "ledger.example"):
            opened = await chat.post(
                "/api/browser/navigate", headers=headers, json={"url": f"https://{site}/"}
            )
            assert opened.status_code == 200
        await chat.get("/api/browser/text", headers=headers)
        return make_agent_result({"summary": "News"})

    assert await browser_step(news, read) == {"summary": "News"}

    first_box, second_box = boxes.boxes
    assert first_box.cookies == [("atlas.example", "login")]
    assert second_box.cookies == [("ledger.example", "login")]
    # The other tools act on the browser of the last page.
    assert boxes.requests[-1].headers["authorization"] == token_of(second_box)
    # Each browser saves its logins to its own owner.
    assert await read_login(druks_db, own_profile) == [first_box.id]
    assert await read_login(druks_db, shared_profile) == [second_box.id]
    assert sorted(boxes.released) == [first_box.id, second_box.id]
    assert not await get_client().keys("agent_browser:*")


async def test_a_step_keeps_a_sign_in_that_came_while_it_worked(
    druks_db, browser_step, news, account, boxes, chat
):
    profile = await make_profile(druks_db, account, is_read_only=False)
    await profile.allow(news.kind)

    async def read(headers, **kwargs):
        opened = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert opened.status_code == 200
        await profile.save_login(make_state([("atlas.example", "new login")]))
        # The time of a sign-in has no part of a second.
        profile.last_refreshed_at += timedelta(seconds=1)
        await druks_db.commit()
        return make_agent_result({"summary": "News"})

    assert await browser_step(news, read) == {"summary": "News"}

    assert await read_login(druks_db, profile) == ["new login"]


async def test_a_login_that_druks_cannot_save_does_not_fail_the_step(
    druks_db, browser_step, news, account, boxes, chat
):
    profile = await make_profile(druks_db, account, is_read_only=False)
    await profile.allow(news.kind)

    async def refuse(command, *, timeout):
        return subprocess.CompletedProcess(command, 1, "", "Chrome is gone")

    async def read(headers, **kwargs):
        opened = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert opened.status_code == 200
        boxes.boxes[0].exec = refuse
        return make_agent_result({"summary": "News"})

    assert await browser_step(news, read) == {"summary": "News"}

    [box] = boxes.boxes
    assert boxes.released == [box.id]
    assert await read_login(druks_db, profile) == ["login"]


@pytest.mark.parametrize(
    ("kind", "is_unattended"), [(AccountKind.OPERATOR, True), (AccountKind.BOT, False)]
)
async def test_a_run_that_no_person_stands_behind_gets_only_shared_logins_even_when_allowed(
    druks_db, browser_step, news, account, boxes, chat, kind, is_unattended
):
    profile = await make_profile(druks_db, account, value="own")
    shared_profile = await make_profile(druks_db, None, is_read_only=False, value="shared")
    await profile.allow(news.kind)
    # A bot account runs only on API key billing.
    await VaultSecret.paste(
        druks_db, Audience.provider("anthropic"), "sk-anthropic", pasted_by=account
    )
    await SettingsOverride.set_agent_billing(druks_db, f"{news.kind}.read", "api_key")
    account.kind = kind
    await druks_db.commit()

    async def read(headers, **kwargs):
        page = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert page.status_code == 200
        reported = await chat.post(
            "/api/browser/sign-in", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert "the step does not start again" in reported.json()["result"]
        again = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert again.status_code == 200
        return make_agent_result({"summary": "News"})

    await browser_step(news, read, is_unattended=is_unattended)

    [box] = boxes.boxes
    assert box.cookies == [("atlas.example", "shared")]
    # The step does not save the state of the login that it reported as signed out,
    # also not after it opens a page of the site again.
    assert not box.added_logins
    assert await read_login(druks_db, shared_profile) == ["shared"]


async def test_a_run_that_a_watcher_started_for_a_person_gets_the_login_that_the_person_allowed(
    druks_db, browser_step, news, account, boxes, chat
):
    profile = await make_profile(druks_db, account, value="own")
    await make_profile(druks_db, None, value="shared")
    await profile.allow(news.kind)
    await druks_db.execute(
        workflow_status.update()
        .where(workflow_status.c.workflow_uuid == news.id)
        .values(attributes={"started_by": "watcher"})
    )

    async def read(headers, **kwargs):
        page = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        assert page.status_code == 200
        return make_agent_result({"summary": "News"})

    await browser_step(news, read)

    [box] = boxes.boxes
    assert box.cookies == [("atlas.example", "own")]


@pytest.mark.parametrize("is_signed_out", [False, True])
async def test_the_step_starts_again_after_the_person_signs_in(
    druks_db, browser_step, news, account, boxes, chat, monkeypatch, is_signed_out
):
    if is_signed_out:
        profile = await make_profile(druks_db, account, is_read_only=False)
        await profile.allow(news.kind)
    url = "https://www.atlas.example/feed"

    async def sign_in(*args, **kwargs):
        await druks_db.refresh(news)
        ask = news.input_request
        profile = await druks_db.get(BrowserProfile, ask["allows"], populate_existing=True)
        assert profile.status == ("stale" if is_signed_out else "needs_login")
        [link] = ask["context"]
        assert link["url"] == f"/browsers/profiles/{profile.id}/login?run={news.id}"
        await profile.save_login(make_state([("atlas.example", "new login")]))
        await druks_db.commit()
        return {"action": "continue"}

    async def read(headers, **kwargs):
        page = await chat.post("/api/browser/navigate", headers=headers, json={"url": url})
        assert page.status_code == 200
        if len(boxes.boxes) == 1:
            asked = await chat.post("/api/browser/sign-in", headers=headers, json={"url": url})
            assert "end your turn" in asked.json()["result"].lower()
            return make_agent_result({})
        return make_agent_result({"summary": "News"})

    monkeypatch.setattr(DBOS, "recv_async", sign_in)

    assert await browser_step(news, read) == {"summary": "News"}

    second_box = boxes.boxes[1]
    assert second_box.cookies == [("atlas.example", "new login")]


async def test_a_chat_turn_opens_the_page_with_the_person_s_profile(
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

    await allow(druks_db, turn, profile)
    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/feed"}
    )
    read = await chat.get("/api/browser/text", headers=turn.headers)

    assert (opened.status_code, read.json()) == (200, {"text": "Atlas"})
    assert opened.json()["readOnly"] == READ_ONLY_MESSAGE
    [box] = boxes.boxes
    assert boxes.egress == ["public"]
    assert "DRUKS_BROWSER_SITE='*'" in box.launch
    assert "DRUKS_BROWSER_RECORDED=1" in box.launch
    await druks_db.refresh(profile)
    assert profile.last_used_at


async def test_a_chat_uses_the_proxy_for_all_browsers_even_on_a_public_page(
    turn, boxes, chat, tmp_path, monkeypatch
):
    proxy = "http://172.17.0.1:8888"
    settings = make_settings(
        tmp_path, browser={"proxy": proxy, "proxy_scope": "all", "timezone": "Europe/Madrid"}
    )
    monkeypatch.setattr(sessions, "get_settings", lambda: settings)

    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://forms.example/"}
    )

    [box] = boxes.boxes
    assert box.files["/work/session/proxy"] == proxy.encode()
    assert "TZ=Europe/Madrid" in box.launch
    assert proxy not in box.launch


async def test_a_chat_has_one_browser_for_the_person_s_logins_and_one_for_the_shared_logins(
    druks_db, account, turn, boxes, chat
):
    first_profile = await make_profile(druks_db, account)
    second_profile = await make_profile(druks_db, account, "beacon.example", is_read_only=False)
    shared_profile = await make_profile(druks_db, None, "ledger.example", value="shared")
    await make_profile(druks_db, account, "other.example")
    for profile in (first_profile, second_profile, shared_profile):
        await allow(druks_db, turn, profile)

    async def navigate(site):
        opened = await chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": f"https://{site}/"}
        )
        assert opened.status_code == 200
        return opened.json()

    atlas = await navigate("www.atlas.example")
    [box] = boxes.boxes
    assert sorted(box.cookies) == [("atlas.example", "login"), ("beacon.example", "login")]
    assert """DRUKS_BROWSER_READ_ONLY_SITES='["atlas.example"]'""" in box.launch
    assert "DRUKS_BROWSER_READ_ONLY=1" not in box.launch
    public_page = await navigate("forms.example")
    beacon = await navigate("beacon.example")

    assert atlas["readOnly"] == READ_ONLY_MESSAGE
    assert "readOnly" not in public_page and "readOnly" not in beacon
    assert boxes.boxes == [box]
    assert {request.headers["authorization"] for request in boxes.requests} == {token_of(box)}
    listed = await chat.get("/api/browsers/recordings", headers={"X-User": account.username})
    [recording] = listed.json()
    assert recording["isOpen"]
    assert (recording["site"], recording["profileId"]) == (None, None)
    # The page of a site whose profile is the shared one opens in the second browser,
    # and the other tools then act on that browser.
    ledger = await navigate("ledger.example")
    await chat.get("/api/browser/text", headers=turn.headers)
    shared_box = boxes.boxes[1]
    assert ledger["readOnly"] == READ_ONLY_MESSAGE
    assert shared_box.cookies == [("ledger.example", "shared")]
    assert boxes.requests[-1].headers["authorization"] == token_of(shared_box)
    assert len(boxes.boxes) == 2
    # Watch tells the two open browsers apart.
    listed = await chat.get("/api/browsers/recordings", headers={"X-User": account.username})
    assert sorted(recording["hasSharedLogins"] for recording in listed.json()) == [False, True]


async def test_a_page_beside_a_read_only_login_of_its_parent_domain_says_so(
    druks_db, account, turn, boxes, chat
):
    mail = await make_profile(druks_db, account, "mail.hub.example")
    docs = await make_profile(druks_db, account, "docs.hub.example", is_read_only=False)
    for profile in (mail, docs):
        await allow(druks_db, turn, profile)

    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://docs.hub.example/"}
    )

    message = READ_ONLY_NEIGHBOR_MESSAGE.format(site="mail.hub.example")
    assert opened.json()["readOnly"] == message


async def test_a_sign_in_to_a_site_with_no_profile_asks_the_person_and_keeps_the_browser(
    druks_db, turn, boxes, chat
):
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://forms.example/apply"}
    )

    asked = await chat.post(
        "/api/browser/sign-in",
        headers=turn.headers,
        json={"url": "https://www.forms.example/login"},
    )

    card = CARD_MESSAGE.format(button="Sign in", action="signs in")
    assert asked.json() == {"result": NO_PROFILE_MESSAGE.format(site="forms.example", ending=card)}
    assert not boxes.released


async def test_a_sign_in_to_a_site_whose_profile_the_page_did_not_open_with_marks_nothing(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://forms.example/apply"}
    )

    asked = await chat.post(
        "/api/browser/sign-in", headers=turn.headers, json={"url": "https://atlas.example/login"}
    )

    assert asked.json() == {"result": HAS_PROFILE_MESSAGE.format(site="atlas.example")}
    await druks_db.refresh(profile)
    assert profile.status == BrowserSessionStatus.READY
    assert not boxes.released


def token_of(box):
    return f"Bearer {box.launch.split('DRUKS_BROWSER_CLIENT_TOKEN=')[1].split()[0]}"


async def test_a_later_message_of_the_chat_uses_the_open_browser(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    # The turn ends, and the person writes again.
    await turn.conversation.end_turn(druks_db, MessageState.REPLIED)
    later = await turn.conversation.create_message(druks_db, "And the next page")
    assert await later.mark_delivered(druks_db)
    await druks_db.commit()

    read = await chat.get("/api/browser/text", headers=turn.headers)

    assert read.json() == {"text": "Atlas"}
    assert [box.id for box in boxes.boxes] == ["box-1"]
    assert not boxes.released


@pytest.mark.parametrize("change", ["read_only", "taken_back", "ended"])
async def test_a_profile_change_closes_the_browser_at_the_next_call(
    druks_db, account, turn, boxes, chat, change
):
    profile = await make_profile(druks_db, account, is_read_only=False)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    if change == "read_only":
        profile.is_read_only = True
    elif change == "taken_back":
        await druks_db.execute(delete(BrowserPermission))
    else:
        a_second_ago = datetime.now(UTC) - timedelta(seconds=1)
        await druks_db.execute(update(BrowserPermission).values(expires_at=a_second_ago))
    await druks_db.commit()

    read = await chat.get("/api/browser/text", headers=turn.headers)

    assert read.status_code == 409
    assert read.json()["detail"] == AgentBrowserGoneError().args[0]
    assert boxes.released == ["box-1"]
    assert not await records()


async def test_each_call_renews_the_browser(druks_db, account, turn, boxes, chat):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    redis = get_client()
    [key] = await records()
    await redis.expire(key, 60)

    await chat.get("/api/browser/text", headers=turn.headers)

    assert boxes.leases == [CHAT_BROWSER_LEASE_SECONDS]
    [(host_id, expires_at)] = boxes.renewed
    assert host_id == "box-1"
    assert expires_at > datetime.now(UTC) + timedelta(seconds=CHAT_BROWSER_IDLE_SECONDS)
    assert await redis.ttl(key) > 60


async def test_a_chat_gets_a_new_browser_after_its_browser_died(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)

    async def navigate():
        return await chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )

    await navigate()
    boxes.boxes[0].forward_local_port = AsyncMock(side_effect=ConnectionRefusedError)

    read = await chat.get("/api/browser/text", headers=turn.headers)
    opened = await navigate()

    assert (read.status_code, opened.status_code) == (409, 200)
    assert [box.id for box in boxes.boxes] == ["box-1", "box-2"]


async def test_a_failed_tool_keeps_the_box_of_an_agent_call(boxes):
    boxes.boxes.append(FakeBox("box-1"))
    lent = AgentBrowser(
        "agent_browser:key-1",
        "box-1",
        "bridge-token",
        site="atlas.example",
        recording_id="recording",
        profile_id="profile",
        agent_call_id="call",
    )

    with pytest.raises(ConnectionResetError):
        async with lent.pinchtab():
            raise ConnectionResetError

    assert not boxes.released


async def test_a_person_with_no_profile_of_their_own_uses_the_shared_one(
    druks_db, account, turn, boxes, chat
):
    shared_profile = await make_profile(druks_db, None)
    turn.conversation.agent_id = None
    await druks_db.commit()

    await allow(druks_db, turn, shared_profile)
    opened = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    assert opened.status_code == 200
    # Each person sees the chats that they allowed, and not those of another person.
    [permission] = await read_permissions(chat, account.username, shared_profile)
    assert permission["conversationId"] == turn.conversation.id
    assert await read_permissions(chat, "other@example.com", shared_profile) == []


async def test_a_permission_holds_in_its_chat_only(druks_db, account, turn, boxes, chat):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    other_chat = await Conversation.create(
        druks_db, account_id=account.id, body="Read it too", agent_id=turn.conversation.agent_id
    )
    message = await other_chat.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()

    refused = await chat.post(
        "/api/browser/navigate",
        headers={**turn.headers, CONVERSATION_HEADER: other_chat.id},
        json={"url": "https://atlas.example/"},
    )

    assert refused.status_code == 403
    assert not boxes.boxes


@pytest.mark.parametrize("url", ["file:///etc/passwd", "https://evil.example\\@atlas.example/"])
async def test_a_chat_opens_only_an_address_that_a_browser_reads_as_druks_does(
    druks_db, account, turn, boxes, chat, url
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)

    refused = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})

    assert refused.status_code == 422
    assert not boxes.boxes


async def test_a_page_of_a_site_whose_profile_is_stale_opens_with_nobody_signed_in(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    # The person's own profile comes before the shared one, which is Ready.
    await make_profile(druks_db, None)
    own_profile = await make_profile(druks_db, account)
    await own_profile.mark_stale()
    await druks_db.commit()
    url = "https://www.atlas.example/news"

    opened = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})
    read = await chat.get("/api/browser/text", headers=turn.headers)
    reply = await finish(druks_db, monkeypatch, turn, [browser_calls(url, "completed")["claude"]])

    assert read.json() == {"text": "Atlas"}
    assert opened.json()["notSignedIn"] == NOT_SIGNED_IN_MESSAGE.format(site="atlas.example")
    [box] = boxes.boxes
    assert "DRUKS_BROWSER_SITE='*'" in box.launch
    assert not reply.shown_page


async def test_only_a_person_s_agent_in_a_running_turn_gets_a_browser(
    druks_db, account, turn, boxes, chat
):
    # A profile that the agent may use, so each refusal comes from where the call stands.
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)

    async def navigate(headers):
        response = await chat.post(
            "/api/browser/navigate", headers=headers, json={"url": "https://atlas.example/"}
        )
        return response

    _, bot_key = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="bot", allowed_tools=["chat_ask"]
    )
    # A chat whose message waits: no turn runs in it.
    waiting = await Conversation.create(druks_db, account_id=account.id, body="Later")
    await druks_db.commit()
    no_turn = BrowserOutsideTurnError().args[0]

    bot = await navigate({**turn.headers, "Authorization": f"Bearer {bot_key}"})
    schedule = current_schedule_id.set("schedule")
    scheduled = await navigate(turn.headers)
    current_schedule_id.reset(schedule)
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


async def test_a_python_session_key_cannot_report_a_signed_out_profile(druks_db, account, chat):
    _, key = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="browser", allowed_tools=list(BROWSER_TOOLS)
    )
    await druks_db.commit()

    reported = await chat.post(
        "/api/browser/sign-in",
        headers={"Authorization": f"Bearer {key}"},
        json={"url": "https://atlas.example/"},
    )

    assert reported.status_code == 403


async def test_a_signed_out_profile_of_the_person_s_own_turns_stale(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    other_profile = await make_profile(druks_db, account, "beacon.example")
    await allow(druks_db, turn, profile)
    await allow(druks_db, turn, other_profile)

    async def navigate():
        return await chat.post(
            "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
        )

    await navigate()

    reported = await chat.post(
        "/api/browser/sign-in", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    after = await chat.get("/api/browser/text", headers=turn.headers)

    card = CARD_MESSAGE.format(button="Sign in", action="signs in")
    assert reported.json() == {
        "result": SIGNED_OUT_OWN_MESSAGE.format(site="atlas.example", ending=card)
    }
    await druks_db.refresh(profile)
    assert profile.status == BrowserSessionStatus.STALE
    await druks_db.refresh(other_profile)
    assert other_profile.is_ready
    assert after.status_code == 200
    assert not boxes.released
    # The person signs in again, and the open browser gets the new login.
    [box] = boxes.boxes
    stale_page = await navigate()
    assert "notSignedIn" in stale_page.json() and not box.added_logins
    await profile.save_login(make_state([("atlas.example", "new login")]))
    # The time of a sign-in keeps no part of a second, and no person signs in twice in
    # one second.
    profile.last_refreshed_at += timedelta(seconds=1)
    await druks_db.commit()
    await navigate()
    assert box.added_logins == [([("atlas.example", "new login")], ["atlas.example"])]
    assert boxes.boxes == [box]


async def test_a_sign_in_page_of_another_site_marks_no_profile_signed_out(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    refused = await chat.post(
        "/api/browser/sign-in", headers=turn.headers, json={"url": "https://accounts.example/"}
    )

    assert refused.status_code == 422
    await druks_db.refresh(profile)
    assert profile.status == BrowserSessionStatus.READY
    assert not boxes.released


async def test_a_signed_out_shared_profile_tells_each_admin_once_for_each_sign_out(
    druks_db, account, turn, boxes, chat, saved_window
):
    # The first account of an installation is an admin.
    assert account.is_admin
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    await admin.set_role(Role.ADMIN)
    shared_profile = await make_profile(druks_db, None)
    await allow(druks_db, turn, shared_profile)

    async def report_sign_out():
        for path in ("navigate", "sign-in"):
            answer = await chat.post(
                f"/api/browser/{path}", headers=turn.headers, json={"url": "https://atlas.example/"}
            )
            assert answer.status_code == 200

    def select_notices(recipient):
        return (
            select(Notification)
            .where(Notification.account_id == recipient.id)
            .order_by(Notification.id)
        )

    await report_sign_out()
    # The next day, the open notice of each admin stands for the profile.
    await get_client().delete(f"{SIGNED_OUT_NOTICE_KEY_PREFIX}{shared_profile.id}")
    await report_sign_out()

    await druks_db.refresh(shared_profile)
    assert shared_profile.status == BrowserSessionStatus.READY
    [notification] = await druks_db.scalars(select_notices(account))
    assert (
        notification.deep_link
        == f"https://druks.example/browsers/profiles/{shared_profile.id}/login"
    )
    assert "atlas.example" in notification.body
    assert account.username not in notification.body
    [item] = (await chat.get("/api/inbox/needs-you", headers={"X-User": account.username})).json()
    assert (item["profileId"], item["loginLabel"]) == (shared_profile.id, shared_profile.site)

    saved = await save(chat, admin.username, shared_profile, message_id=None)

    assert saved.status_code == 204
    for recipient in (admin, account):
        [notice] = await druks_db.scalars(select_notices(recipient))
        await druks_db.refresh(notice)
        assert notice.resolved_by == admin.id
        assert notice.resolved_at

    # The site signs the profile out again on the same day.
    await report_sign_out()
    for recipient in (admin, account):
        resolved, new = await druks_db.scalars(select_notices(recipient))
        assert resolved.resolved_at
        assert not new.resolved_at


async def test_only_the_person_takes_back_a_permission(druks_db, account, turn, chat):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    [permission] = await read_permissions(chat, account.username, profile)
    address = f"/api/browsers/profiles/{profile.id}/permissions/{permission['id']}"

    by_key = await chat.delete(address, headers={"Authorization": turn.headers["Authorization"]})
    by_other = await chat.delete(address, headers={"X-User": "other@example.com"})
    removed = await chat.delete(address, headers={"X-User": account.username})

    assert (by_key.status_code, by_other.status_code, removed.status_code) == (401, 404, 204)
    assert await read_permissions(chat, account.username, profile) == []


async def test_a_chat_in_a_channel_gets_the_link_to_its_card(druks_db, account, turn, boxes, chat):
    profile = await make_profile(druks_db, account)
    turn.conversation.source = "whatsapp"
    await druks_db.commit()
    link = f"https://druks.example/chat/{turn.conversation.id}"

    refused = await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    reported = await chat.post(
        "/api/browser/sign-in", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    allow_card = CARD_MESSAGE.format(button="Allow", action="allows it")
    assert refused.json()["detail"] == (
        "The person has not allowed you in this chat to use the browser profile for "
        "atlas.example. This channel shows no card, and the web chat does. Give the person "
        f"this link to this chat: {link}. {allow_card}"
    )
    sign_in_card = CARD_MESSAGE.format(button="Sign in", action="signs in")
    assert reported.json()["result"].endswith(
        f"Give the person this link to this chat: {link}. {sign_in_card}"
    )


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

    card = CARD_MESSAGE.format(button="Allow", action="allows it")
    assert refused.json()["detail"] == (
        "The person has not allowed you in this chat to use the browser profile for "
        "atlas.example. This channel shows no card, and the web chat does. Tell the person "
        f"to open this chat in Druks. {card}"
    )


def browser_calls(
    url: str, status: str = "failed", *, tool: str = NAVIGATE_TOOL
) -> dict[str, dict]:
    """A call of a reply to a browser tool, as the adapter of each harness reports it."""
    arguments = {"url": url}
    return {
        "claude": {
            "toolCallId": "navigate",
            "status": status,
            "_meta": {"claudeCode": {"toolName": f"mcp__druks__{tool}"}},
            "rawInput": arguments,
            "textOffset": 0,
        },
        "codex": {
            "toolCallId": "navigate",
            "status": status,
            "_meta": {"is_mcp_tool_call": True},
            "rawInput": {"server": "druks", "tool": tool, "arguments": arguments},
            "textOffset": 0,
        },
        "opencode": {
            "toolCallId": "navigate",
            "status": status,
            "title": f"druks_{tool}",
            "rawInput": arguments,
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
async def test_a_reply_whose_agent_may_not_use_the_profile_shows_the_card(
    druks_db, account, turn, chat, monkeypatch, harness
):
    await make_profile(druks_db, account)

    reply = await finish(
        druks_db,
        monkeypatch,
        turn,
        [browser_calls("https://www.atlas.example/feed")[harness]],
        harness=harness,
    )

    assert reply.shown_page == f"/chat/browser/{reply.id}"
    assert await read_card(chat, account.username, reply) == {
        "text": "Scout wants to use your browser profile for atlas.example in this chat.",
        "buttons": ["Not now", "Allow"],
    }


@pytest.mark.parametrize("harness", ["claude", "codex", "opencode"])
async def test_a_reply_that_asks_for_a_sign_in_to_a_site_with_no_profile_shows_the_card(
    druks_db, account, turn, chat, monkeypatch, harness
):
    opened = browser_calls("https://search.example/", "completed")
    asked = browser_calls("https://www.atlas.example/login", "completed", tool=SIGN_IN_TOOL)

    reply = await finish(
        druks_db, monkeypatch, turn, [opened[harness], asked[harness]], harness=harness
    )

    assert await read_card(chat, account.username, reply) == {
        "text": "Scout wants to use your browser profile for atlas.example in this chat.",
        "buttons": ["Not now", "Sign in"],
    }


async def test_a_reply_whose_last_page_opened_with_no_profile_shows_no_card(
    druks_db, turn, monkeypatch
):
    calls = browser_calls("https://forms.example/apply", "completed")

    reply = await finish(druks_db, monkeypatch, turn, [calls["claude"]])

    assert not reply.shown_page


async def test_a_sign_in_to_a_site_whose_profile_is_stale_shows_the_card(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    await profile.mark_stale()
    await druks_db.commit()
    url = "https://www.atlas.example/news"
    await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})

    asked = await chat.post("/api/browser/sign-in", headers=turn.headers, json={"url": url})
    calls = [
        browser_calls(url, "completed")["claude"],
        browser_calls(url, tool=SIGN_IN_TOOL)["claude"],
    ]
    reply = await finish(druks_db, monkeypatch, turn, calls)

    card = CARD_MESSAGE.format(button="Sign in", action="signs in")
    assert asked.json()["detail"] == f"The browser profile for atlas.example is signed out. {card}"
    assert await read_card(chat, account.username, reply) == {
        "text": "Scout wants to use your browser profile for atlas.example in this chat.",
        "buttons": ["Not now", "Sign in"],
    }


async def test_a_reply_in_a_channel_shows_the_card_to_the_web_chat(
    druks_db, account, turn, chat, monkeypatch
):
    await make_profile(druks_db, account)
    turn.conversation.source = "whatsapp"
    await druks_db.commit()

    reply = await finish(
        druks_db, monkeypatch, turn, [browser_calls("https://atlas.example/")["claude"]]
    )

    assert reply.shown_page == f"/chat/browser/{reply.id}"
    assert (await read_card(chat, account.username, reply))["buttons"] == ["Not now", "Allow"]


@pytest.mark.parametrize("case", ["allowed", "stopped", "schedule", "file"])
async def test_a_reply_shows_no_card_when_the_person_has_nothing_to_answer(
    druks_db, account, turn, chat, monkeypatch, case
):
    profile = await make_profile(druks_db, account)
    url, status = "https://atlas.example/", "replied"
    if case == "allowed":
        await allow(druks_db, turn, profile)
    elif case == "stopped":
        status = "cancelled"
    elif case == "schedule":
        turn.conversation.kind = ConversationKind.SCHEDULE
    else:
        url = "file://atlas.example/etc/passwd"
    await druks_db.commit()

    reply = await finish(druks_db, monkeypatch, turn, [browser_calls(url)["claude"]], status=status)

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
        [connect, browser_calls("https://atlas.example/")["claude"]],
    )

    assert reply.shown_page == f"/chat/tools/{reply.id}"


async def test_a_profile_that_the_agent_reports_signed_out_asks_to_sign_in_again(
    druks_db, account, turn, boxes, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    await chat.post(
        "/api/browser/sign-in", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    # The turn's end reads the profile that the request of the agent marked.
    await druks_db.refresh(profile)

    opened = browser_calls("https://atlas.example/", "completed")
    asked = browser_calls("https://atlas.example/", "completed", tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [opened["claude"], asked["claude"]])

    assert (await read_card(chat, account.username, reply))["buttons"] == ["Not now", "Sign in"]


async def test_allow_lets_the_agent_go_on(druks_db, account, turn, chat, monkeypatch, started):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [browser_calls("https://atlas.example/")["claude"]]
    )

    allowed = await click(chat, account.username, reply)
    again = await click(chat, account.username, reply)

    assert (allowed.status_code, allowed.json()) == (200, None)
    assert again.status_code == 409
    assert await BrowserPermission.exists(
        druks_db, conversation_id=turn.conversation.id, profile_id=profile.id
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
        "text": "Scout can use your browser profile for atlas.example in this chat.",
        "buttons": [],
    }


async def test_a_login_that_the_person_allows_later_goes_into_the_open_browser(
    druks_db, account, turn, boxes, chat, monkeypatch, started
):
    for site in ("atlas.example", "beacon.example"):
        await allow(druks_db, turn, await make_profile(druks_db, account, site))
    await make_profile(druks_db, account, "journal.example")
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    [box] = boxes.boxes
    url = "https://journal.example/news"
    refused = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})
    assert refused.status_code == 403
    reply = await finish(druks_db, monkeypatch, turn, [browser_calls(url)["claude"]])

    allowed = await click(chat, account.username, reply)
    message = await turn.conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    opened = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})

    assert (allowed.status_code, opened.status_code) == (200, 200)
    assert opened.json()["readOnly"] == READ_ONLY_MESSAGE
    assert box.added_logins == [([("journal.example", "login")], ["journal.example"])]
    assert boxes.boxes == [box]
    assert boxes.requests[-1].headers["authorization"] == token_of(box)


async def test_sign_in_makes_the_person_s_profile_and_opens_its_window(
    druks_db, account, turn, chat, monkeypatch, started
):
    shared_profile = await make_profile(druks_db, None)
    await shared_profile.mark_stale()
    await druks_db.commit()
    asked = browser_calls("https://atlas.example/", tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [asked["claude"]])

    first_click = await click(chat, account.username, reply)
    second_click = await click(chat, account.username, reply)
    await turn.conversation.create_message(druks_db, "Never mind")
    await druks_db.commit()

    own_profile = await BrowserProfile.lookup(druks_db, account=account, host="atlas.example")
    window = f"https://druks.example/browsers/profiles/{own_profile.id}/login?message={reply.id}"
    assert first_click.json() == second_click.json() == {"url": window}
    assert (own_profile.account_id, own_profile.is_read_only) == (account.id, True)
    # The save of the window gives the permission, not the click that opens it.
    assert not await BrowserPermission.exists(
        druks_db, conversation_id=turn.conversation.id, profile_id=own_profile.id
    )
    started.assert_not_awaited()
    assert (await read_card(chat, account.username, reply))["buttons"] == []


async def test_sign_in_opens_the_window_at_the_host_of_the_click_when_druks_has_no_address(
    druks_db, account, turn, chat, monkeypatch, started
):
    asked = browser_calls("https://atlas.example/", "completed", tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [asked["claude"]])
    monkeypatch.setattr(get_settings().urls, "endpoint", "")

    answer = await chat.post(
        f"/api/chat/messages/{reply.id}/browser-card",
        headers={"X-User": account.username, "Host": "druks.test:8001"},
    )

    own_profile = await BrowserProfile.lookup(druks_db, account=account, host="atlas.example")
    assert answer.json() == {
        "url": f"https://druks.test:8001/browsers/profiles/{own_profile.id}/login?message={reply.id}"
    }


async def test_only_the_person_of_the_chat_answers_a_card_that_the_chat_shows(
    druks_db, account, turn, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [browser_calls("https://atlas.example/")["claude"]]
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
        druks_db, conversation_id=turn.conversation.id, profile_id=profile.id
    )


async def test_an_agent_that_turned_private_gets_no_profile_from_its_card(
    druks_db, account, turn, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    reply = await finish(
        druks_db, monkeypatch, turn, [browser_calls("https://atlas.example/")["claude"]]
    )
    other_account = await Account.get_or_create(druks_db, "other@example.com")
    turn.conversation.agent.owner_id = other_account.id
    await druks_db.commit()

    clicked = await click(chat, account.username, reply)

    assert clicked.status_code == 404
    assert (await read_card(chat, account.username, reply))["buttons"] == []
    assert not await BrowserPermission.exists(
        druks_db, conversation_id=turn.conversation.id, profile_id=profile.id
    )


@pytest.fixture
def saved_window(monkeypatch):
    """A sign-in window whose save stores a login. No browser runs."""

    async def save(profile):
        await profile.save_login(make_state([(profile.site, "login")]))

    monkeypatch.setattr(
        LoginWindow, "get_for_profile", AsyncMock(return_value=SimpleNamespace(save=save))
    )


async def save(chat, email, profile, message_id):
    return await chat.post(
        f"/api/browsers/profiles/{profile.id}/login-window/save",
        headers={"X-User": email},
        json={"messageId": message_id} if message_id else None,
    )


async def test_the_save_of_a_card_s_sign_in_lets_the_agent_go_on(
    druks_db, account, turn, chat, monkeypatch, started, saved_window
):
    asked = browser_calls("https://atlas.example/", "completed", tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [asked["claude"]])
    await click(chat, account.username, reply)
    own_profile = await BrowserProfile.lookup(druks_db, account=account, host="atlas.example")

    saved = await save(chat, account.username, own_profile, reply.id)

    assert saved.status_code == 204
    started.assert_awaited_once_with(chat_service.deliver, turn.conversation.id)
    newest = await druks_db.scalar(
        select(Message.body)
        .where(Message.conversation_id == turn.conversation.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
    )
    assert newest == BROWSER_ALLOWED_MESSAGE.format(site="atlas.example")
    assert await BrowserPermission.exists(
        druks_db, conversation_id=turn.conversation.id, profile_id=own_profile.id
    )


async def test_the_save_of_a_question_s_sign_in_answers_only_the_workflow_that_asked(
    druks_db, account, chat, monkeypatch, saved_window
):
    """The save answers the run whose question names the profile. A run that waits for
    another profile, or for another person, gets no answer."""
    profile = await make_profile(druks_db, account)
    other_account = await Account.get_or_create(druks_db, "other@example.com")
    ask = {"presentation": "in_app", "allows": profile.id, "approver": account.username}
    run_ids = [
        (
            await seed_run(
                druks_db,
                kind="chat.run_task",
                account_id=account.id,
                state="parked",
                input_gate="ask",
                input_request=request,
            )
        ).id
        for request in (
            ask,
            {**ask, "allows": "another"},
            {**ask, "approver": other_account.username},
        )
    ]
    await druks_db.commit()
    resumes = []

    async def resume(self, **fields):
        resumes.append((self.id, fields))
        return True

    monkeypatch.setattr(Run, "resume", resume)

    for run_id in run_ids:
        saved = await chat.post(
            f"/api/browsers/profiles/{profile.id}/login-window/save",
            headers={"X-User": account.username},
            json={"runId": run_id},
        )
        assert saved.status_code == 204

    assert resumes == [(run_ids[0], {"action": "continue", "answered_by": account.username})]


async def test_the_delete_of_a_profile_answers_the_workflow_that_waits_for_it(
    druks_db, account, chat, monkeypatch
):
    profile = await make_profile(druks_db, account)
    ask = {"presentation": "in_app", "allows": profile.id, "approver": account.username}
    run = await seed_run(
        druks_db,
        kind="chat.run_task",
        account_id=account.id,
        state="parked",
        input_gate="ask",
        input_request=ask,
    )
    await druks_db.commit()
    resumes = []

    async def resume(self, **fields):
        resumes.append((self.id, fields))
        return True

    monkeypatch.setattr(Run, "resume", resume)

    deleted = await chat.delete(
        f"/api/browsers/profiles/{profile.id}", headers={"X-User": account.username}
    )

    assert deleted.status_code == 204
    assert resumes == [(run.id, {"action": "continue", "answered_by": account.username})]


async def test_a_page_opens_with_the_profile_after_the_sign_in_of_its_card(
    druks_db, account, turn, boxes, chat, monkeypatch, started, saved_window
):
    profile = await make_profile(druks_db, account)
    await profile.mark_stale()
    await druks_db.commit()
    url = "https://www.atlas.example/news"
    opened = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})
    asked = browser_calls(url, tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [asked["claude"]])

    await click(chat, account.username, reply)
    await save(chat, account.username, profile, reply.id)
    message = await turn.conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    reopened = await chat.post("/api/browser/navigate", headers=turn.headers, json={"url": url})

    assert (opened.status_code, reopened.status_code) == (200, 200)
    assert reopened.json()["readOnly"] == READ_ONLY_MESSAGE
    [box] = boxes.boxes
    assert box.added_logins == [([("atlas.example", "login")], ["atlas.example"])]


async def test_a_save_lets_no_agent_go_on_with_no_card_or_after_a_later_message(
    druks_db, account, turn, chat, monkeypatch, started, saved_window
):
    asked = browser_calls("https://atlas.example/", "completed", tool=SIGN_IN_TOOL)
    reply = await finish(druks_db, monkeypatch, turn, [asked["claude"]])
    await click(chat, account.username, reply)
    own_profile = await BrowserProfile.lookup(druks_db, account=account, host="atlas.example")

    answers = [await save(chat, account.username, own_profile, None)]
    await turn.conversation.create_message(druks_db, "Never mind")
    await druks_db.commit()
    answers.append(await save(chat, account.username, own_profile, reply.id))

    assert [answer.status_code for answer in answers] == [204, 204]
    started.assert_not_awaited()


async def test_steps_keep_the_field_name_and_drop_secrets(
    druks_db, account, turn, boxes, chat, recorder
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    recording = {
        "now": 0,
        "url": "https://atlas.example/?token=secret#secret",
        "isStep": False,
        "click": None,
        "screenRecording": None,
        "pauses": [],
    }
    recorder += [recording, recording, recording]
    await chat.post(
        "/api/browser/navigate",
        headers=turn.headers,
        json={"url": "https://atlas.example/?token=secret#secret"},
    )
    await chat.get("/api/browser/snapshot", headers=turn.headers)
    await chat.post(
        "/api/browser/action",
        headers=turn.headers,
        json={"kind": "type", "fields": {"ref": "e1", "text": "secret"}},
    )
    await chat.post(
        "/api/browser/action", headers=turn.headers, json={"kind": "click", "fields": {"ref": "e9"}}
    )

    entries = (await druks_db.scalars(select(BrowserEntry).order_by(BrowserEntry.started_at))).all()
    assert [entry.step for entry in entries] == [
        "Opened atlas.example/",
        "Read the page",
        "Typed in Email",
    ]
    assert {entry.address for entry in entries} == {"atlas.example/"}


async def test_simultaneous_tools_commit_one_recording(druks_db, account, turn, boxes):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    first_browser, _ = await AgentBrowser.navigate_in_chat(
        druks_db, conversation=turn.conversation, url="https://atlas.example/"
    )
    await first_browser.keep_as_last()
    second_browser = await AgentBrowser.get_for_chat(druks_db, turn.conversation)

    await asyncio.gather(routes.browser_text(first_browser), routes.browser_text(second_browser))

    recording = (await druks_db.scalars(select(BrowserRecording))).one()
    entries = await BrowserEntry.list_for_recording(druks_db, recording.id)
    assert [entry.step for entry in entries] == ["Read the page", "Read the page"]


async def test_a_reopened_chat_browser_starts_another_recording(
    druks_db, account, turn, boxes, chat
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )
    browser = await AgentBrowser.get_for_chat(druks_db, turn.conversation)
    await browser.close()
    boxes.renewed.clear()
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/"}
    )

    headers = {"X-User": account.username}
    [key] = await records()
    await get_client().expire(key, 60)
    listed = await chat.get("/api/browsers/recordings", headers=headers)
    newest, oldest = listed.json()
    assert newest["isOpen"] and not oldest["isOpen"]
    assert newest["agent"] == "Scout"
    refused = await chat.delete(f"/api/browsers/recordings/{newest['id']}", headers=headers)
    assert refused.status_code == 422
    assert not boxes.renewed
    assert await get_client().ttl(key) <= 60


async def test_a_step_keeps_its_screen_recording_and_the_one_before_it(
    druks_db, account, turn, boxes, chat, recorder
):
    profile = await make_profile(druks_db, account)
    await allow(druks_db, turn, profile)
    await chat.post(
        "/api/browser/navigate", headers=turn.headers, json={"url": "https://atlas.example/feed"}
    )
    browser = await AgentBrowser.get_for_chat(druks_db, turn.conversation)
    await druks_db.execute(delete(BrowserRecording))
    await druks_db.commit()
    click = {"elapsed": 1, "x": 20, "y": 30, "pageWidth": 1904, "pageHeight": 990}
    recorder.append(
        {
            # The box's clock differs from the one of Druks.
            "now": 9000,
            "url": "https://atlas.example/feed",
            "isStep": True,
            "click": click,
            "screenRecording": {"startedAt": 5000, "duration": 2.5, "data": "c3RlcA=="},
            "pauses": [{"startedAt": 1000, "duration": 0.5, "data": "cGF1c2U="}],
        }
    )
    answer = await chat.post(
        "/api/browser/action",
        headers=turn.headers,
        json={"kind": "scroll", "fields": {"scrollY": 700}},
    )

    headers = {"X-User": account.username}
    detail = await chat.get(f"/api/browsers/recordings/{browser.recording_id}", headers=headers)
    pause, step = detail.json()["entries"]
    assert (pause["elapsed"], step["elapsed"], detail.json()["duration"]) == (0, 3, 5.5)
    assert (step["step"], step["click"]) == ("Scrolled", click)
    assert step["screenshot"]["url"] == answer.json()["screenshot"]
    paused = await chat.get(pause["screenRecording"]["url"], headers=headers)
    assert paused.content == b"pause"
    played = await chat.get(
        step["screenRecording"]["url"], headers=headers | {"Range": "bytes=0-1"}
    )
    assert (played.status_code, played.content) == (206, b"st")
    assert played.headers["content-disposition"].startswith("inline")
