import json
import os
import shlex
import shutil
import signal
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from druks.accounts.dependencies import require_operator
from druks.accounts.models import Account
from druks.browser import login, sessions
from druks.browser.enums import BrowserSessionStatus
from druks.browser.exceptions import BrowserExportError, BrowserLoginWindowGoneError
from druks.browser.login import LoginWindow, is_same_origin
from druks.browser.models import BrowserProfile, BrowserState
from druks.db import db_session
from druks.models import Base
from druks.settings import Machine, configure_settings
from druks.testing import make_settings
from fastapi import HTTPException, WebSocket


class FakeSandbox:
    def __init__(self, sandbox_id: str) -> None:
        self.id = sandbox_id
        self.files: dict[str, bytes] = {}
        self.launch_command: str | None = None
        self.export_exit_code = 0
        self.export_payload = b'{"cookies": [], "origins": []}'

    async def exec(
        self, command: list[str], *, timeout: float = 30.0
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        if command[:2] == ["sh", "-c"] and "session-launch --headed" in command[2]:
            self.launch_command = command[2]
            self.files["/work/session/.runtime/ready.json"] = b"{}\n"
        if command[:2] == ["/work/session/session-state", "convert"]:
            self.files[f"/work/session/{command[2]}.json"] = self.export_payload
        if command == ["/work/session/session-state", "export"]:
            if self.export_exit_code:
                return subprocess.CompletedProcess(command, self.export_exit_code, "", "failed")
            self.files["/work/session/out/state.json"] = self.export_payload
        return subprocess.CompletedProcess(command, 0, "", "")

    async def upload_file(self, *, local, remote: str, mode: int = 0o600) -> None:
        del mode
        self.files[remote] = local.read_bytes()

    async def write_secret(self, *, remote: str, secret: str, mode: int = 0o600) -> None:
        del mode
        self.files[remote] = secret.encode()

    async def download(self, *, remote: str, local) -> None:
        local.write_bytes(self.files[remote])

    async def aclose(self) -> None:
        pass


class FakeSandboxClient:
    def __init__(self) -> None:
        self.browsers: list[FakeSandbox] = []
        self.provisions: list[dict[str, str]] = []
        self.released: list[str] = []

    async def provision(
        self, *, machine: Machine, template: str, egress: str, lease_seconds: int
    ) -> FakeSandbox:
        self.provisions.append({"machine": machine, "template": template, "egress": egress})
        browser = FakeSandbox(f"browser-{len(self.browsers) + 1}")
        self.browsers.append(browser)
        return browser

    @asynccontextmanager
    async def attach(self, *, host_id: str):
        yield next(browser for browser in self.browsers if browser.id == host_id)

    async def release(self, *, host_id: str) -> None:
        self.released.append(host_id)


@pytest.fixture
def window_runtime(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    client = FakeSandboxClient()
    monkeypatch.setattr(login, "sandbox_client", client)
    monkeypatch.setattr(login, "get_settings", lambda: settings)
    monkeypatch.setattr(sessions, "sandbox_client", client)
    monkeypatch.setattr(sessions, "get_template_id", AsyncMock(return_value="browser-template"))
    return client


async def create_session() -> BrowserProfile:
    account = await Account.get_or_create(db_session(), "owner@example.com")
    return await BrowserProfile.create(
        db_session(), account=account, site="acme.example", is_read_only=True
    )


@pytest.fixture
def chrome(window_runtime, tmp_path, unused_tcp_port, monkeypatch):
    """Run the scripts of the box here, with a real Chrome, in a directory of the test.
    Each worker has its own CDP port."""
    prefix = Path(os.environ.get("RUNNER_TEMP", "frontend")).resolve()
    playwright = prefix / "node_modules/playwright"
    if "CI" not in os.environ and not (playwright.exists() and shutil.which("google-chrome")):
        pytest.skip("Install Google Chrome and the frontend dependencies to run the browser.")

    async def upload(self, *, local, remote, mode=0o600):
        data = local.read_bytes()
        if mode == 0o755:
            data = data.replace(b"/opt/druks-browser/node_modules/playwright", bytes(playwright))
            data = data.replace(b"/work/session", bytes(tmp_path))
            data = data.replace(b"9222", str(unused_tcp_port).encode())
        Path(remote).write_bytes(data)
        Path(remote).chmod(mode)

    async def write_secret(self, *, remote, secret, mode=0o600):
        Path(remote).write_text(secret)

    async def download(self, *, remote, local):
        shutil.copyfile(remote, local)

    async def execute(self, command, *, timeout):
        if command[0] == "sh":
            script = command[2].replace("--headed", "--headless")
            script = script.replace("https://acme.example", "about:blank")
            command[2] = script.replace("launcher=$!", "launcher=$!; echo $launcher > pid")
        return subprocess.run(
            command, cwd=tmp_path, timeout=timeout, capture_output=True, text=True
        )

    def visit(script):
        result = subprocess.check_output(
            [
                "node",
                "-e",
                f"""
                const {{ chromium }} = require("{playwright}");
                const CDP_URL = "http://127.0.0.1:{unused_tcp_port}";
                """
                """
                async function visit(context) {
                  const page = await context.newPage();
                  await page.route("**/*", route => route.fulfill({ body: "<html></html>" }));
                """
                + script
                + """
                }
                chromium.connectOverCDP(CDP_URL).then(async browser => {
                  try {
                    console.log(JSON.stringify(await visit(browser.contexts()[0])));
                  } finally {
                    await browser.close();
                  }
                });
                """,
            ],
            cwd=tmp_path,
        )
        return json.loads(result)

    monkeypatch.setattr(sessions, "SESSION_ROOT", str(tmp_path))
    monkeypatch.setattr(FakeSandbox, "upload_file", upload)
    monkeypatch.setattr(FakeSandbox, "write_secret", write_secret)
    monkeypatch.setattr(FakeSandbox, "download", download)
    monkeypatch.setattr(FakeSandbox, "exec", execute)
    yield visit
    pid = tmp_path / "pid"
    if pid.exists():
        os.kill(int(pid.read_text()), signal.SIGTERM)


async def test_window_saves_the_login_across_domains(chrome):
    profile = await create_session()
    window = await LoginWindow.open(profile)
    chrome("""
        await page.goto("https://identity.example");
        await page.evaluate(async () => {
          document.cookie = "id=person";
          localStorage.setItem("user", "person");
          await new Promise((resolve, reject) => {
            const request = indexedDB.open("login");
            request.onupgradeneeded = () => request.result.createObjectStore("users").put("me", 1);
            request.onsuccess = () => { request.result.close(); resolve(); };
            request.onerror = () => reject(request.error);
          });
        });
        await page.goto("https://acme.example");
        await page.evaluate(() => document.cookie = "login=person");
        return page.url();
    """)

    await window.save(profile)

    # The next sign-in window of the person gets the state of each domain.
    state = json.loads(await BrowserState.read(db_session(), [profile], is_sign_in=True))
    assert {cookie["domain"] for cookie in state["cookies"]} == {"identity.example", profile.site}
    [identity] = state["origins"]
    assert identity["origin"] == "https://identity.example"
    assert identity["localStorage"] == [{"name": "user", "value": "person"}]
    assert identity["indexedDB"][0]["stores"][0]["records"][0]["value"] == "me"
    # The browser of an agent gets the state of the site of the profile only.
    login = json.loads(await BrowserState.read(db_session(), [profile]))
    assert [cookie["domain"] for cookie in login["cookies"]] == [profile.site]
    assert not login["origins"]


def make_login_cookie(site: str) -> dict:
    return {
        "domain": f".{site}",
        "name": "login",
        "value": site,
        "path": "/",
        "expires": -1,
        "httpOnly": False,
        "secure": True,
        "sameSite": "Lax",
    }


async def test_add_login_keeps_the_open_page_and_the_export_has_each_login(chrome, window_runtime):
    first_profile = await create_session()
    owner = await Account.get_or_create(db_session(), "owner@example.com")
    second_profile = await BrowserProfile.create(
        db_session(), account=owner, site="journal.example", is_read_only=False
    )
    for profile in (first_profile, second_profile):
        cookie = make_login_cookie(profile.site)
        origin = {
            "origin": f"https://{profile.site}",
            "localStorage": [{"name": "user", "value": profile.site}],
        }
        await profile.save_login(json.dumps({"cookies": [cookie], "origins": [origin]}).encode())

    await sessions.open_browser(first_profile.site, [first_profile], env={}, proxy="")
    [browser] = window_runtime.browsers
    login_cookie = chrome("""
        await page.goto("https://acme.example");
        return page.evaluate(() => {
          window.note = "unsaved";
          localStorage.user = "updated";
          return document.cookie;
        });
    """)
    assert login_cookie == "login=acme.example"

    await sessions.add_login(browser, second_profile)

    pages = chrome("""
        const first = context.pages().find(tab => tab.url() === "https://acme.example/");
        await page.goto("https://journal.example");
        return [
          await first.evaluate(() => [window.note, document.cookie, localStorage.user]),
          await page.evaluate(() => [document.cookie, localStorage.user]),
        ];
    """)
    assert pages == [
        ["unsaved", "login=acme.example", "updated"],
        ["login=journal.example", second_profile.site],
    ]
    state = json.loads(await sessions.export_state(browser, first_profile.site))
    assert {cookie["domain"] for cookie in state["cookies"]} == {
        ".acme.example",
        ".journal.example",
    }
    assert {origin["origin"]: origin["localStorage"] for origin in state["origins"]} == {
        "https://acme.example": [{"name": "user", "value": "updated"}],
        "https://journal.example": [{"name": "user", "value": "journal.example"}],
    }


async def test_read_only_drops_only_the_form_of_its_login(chrome):
    profiles = []
    for site, is_read_only in (("atlas.localhost", True), ("journal.localhost", False)):
        profile = await BrowserProfile.create(
            db_session(), account=None, site=site, is_read_only=is_read_only
        )
        cookie = make_login_cookie(site)
        cookie["secure"] = False
        await profile.save_login(json.dumps({"cookies": [cookie], "origins": []}).encode())
        profiles.append(profile)

    atlas, journal = profiles
    env = {
        "DRUKS_BROWSER_SITE": sessions.EACH_HOST,
        "DRUKS_BROWSER_READ_ONLY_SITES": json.dumps([atlas.site]),
    }
    await sessions.open_browser(None, profiles, env=env, proxy="")

    requests = chrome("""
        const requests = [];
        const server = require("node:http").createServer((request, response) => {
          if (request.url === "/") {
            requests.push([request.method, request.headers.cookie]);
          }
          response.setHeader("Content-Type", "text/html");
          response.end('<form method="post"><button>Send</button></form>');
        });
        await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
        try {
          for (const host of ["www.atlas.localhost", "journal.localhost"]) {
            // Each host has its own tab, so the page that a form opens does not
            // interrupt the next goto.
            const tab = await context.newPage();
            await tab.goto(`http://${host}:${server.address().port}/`);
            const submitted = tab.waitForEvent(
              host === "www.atlas.localhost" ? "requestfailed" : "requestfinished",
              request => request.method() === "POST",
            );
            await tab.evaluate(() => document.forms[0].submit());
            await submitted;
          }
          return requests;
        } finally {
          // Node does not exit while Chrome keeps a connection to the server.
          server.closeAllConnections();
          server.close();
        }
    """)

    assert requests == [
        ["GET", "login=atlas.localhost"],
        ["GET", "login=journal.localhost"],
        ["POST", "login=journal.localhost"],
    ]


async def test_a_proxy_with_no_password_gets_each_request_through_the_relay(
    chrome, unused_tcp_port_factory
):
    port = unused_tcp_port_factory()
    await sessions.open_browser(None, [], env={}, proxy=f"http://127.0.0.1:{port}")

    statuses, requests = chrome(
        f"const port = {port};"
        """
        const requests = [];
        const proxy = require("node:http").createServer((request, response) => {
          requests.push([request.url, request.headers["proxy-authorization"] || null]);
          response.setHeader("Access-Control-Allow-Origin", "*");
          response.end();
        });
        await new Promise(resolve => proxy.listen(port, "127.0.0.1", resolve));
        try {
          const tab = await context.newPage();
          const refused = await tab.goto("http://10.0.0.5/");
          // Chrome can refuse a public http:// page when https fails. A fetch goes as is.
          const status = await tab.evaluate(
            () => fetch("http://93.184.216.34/").then(response => response.status),
          );
          return [[refused.status(), status], requests];
        } finally {
          proxy.closeAllConnections();
          proxy.close();
        }
    """
    )

    # The relay refuses the private address, so the proxy gets only the public one.
    assert statuses == [403, 200]
    assert ["http://93.184.216.34/", None] in requests
    assert not any(url.startswith("http://10.0.0.5") for url, _ in requests)


async def test_profile_directory_opens_signed_in_and_becomes_the_state_of_its_owner(
    chrome, tmp_path
):
    profile = await create_session()
    directory = tmp_path / "saved"
    directory.mkdir()
    cookies = [{"domain": profile.site, "name": "login", "value": "person", "path": "/"}]
    (directory / "druks-session-cookies.json").write_text(json.dumps(cookies))
    archive = shutil.make_archive(str(tmp_path / "login"), "gztar", directory)
    profile.profile_directory = Path(archive).read_bytes()
    profile.status = BrowserSessionStatus.READY
    profile.last_refreshed_at = Base.utc_now()
    await db_session().flush()
    await db_session().refresh(profile)

    await sessions.open_browser(profile.site, [profile], env={}, proxy="")

    login_cookie = chrome("""
        await page.goto("https://acme.example");
        return page.evaluate(() => document.cookie);
    """)
    assert login_cookie == "login=person"
    await db_session().refresh(profile)
    assert not profile.profile_directory
    state = json.loads(await BrowserState.read(db_session(), [profile]))
    assert state["cookies"][0]["value"] == "person"


async def test_open_converts_a_profile_directory_and_keeps_the_status(window_runtime):
    client = window_runtime
    profile = await create_session()
    profile.profile_directory = b"profile-archive"
    profile.last_refreshed_at = Base.utc_now()
    await profile.mark_stale()

    await LoginWindow.open(profile)

    browser = client.browsers[0]
    assert browser.files[f"/work/session/{profile.id}.tar.gz"] == b"profile-archive"
    assert "session-launch --headed >" in browser.launch_command
    assert "/work/session/state.json" in browser.files
    db_session().expunge_all()
    stored = await db_session().get(BrowserProfile, profile.id)
    assert not stored.profile_directory
    assert stored.status == BrowserSessionStatus.STALE


async def test_login_launch_leaves_the_box_untouched_when_nothing_is_set(window_runtime):
    client = window_runtime

    await LoginWindow.open(await create_session())

    assert "/work/session/proxy" not in client.browsers[0].files
    assert "TZ=" not in (client.browsers[0].launch_command or "")


async def test_login_launch_opens_on_the_session_site(window_runtime):
    client = window_runtime

    await LoginWindow.open(await create_session())

    command = client.browsers[0].launch_command or ""
    assert "DRUKS_BROWSER_URL=https://acme.example" in command
    assert "DRUKS_BROWSER_LOGIN=1" in command


def _runtime_with_browser(tmp_path, monkeypatch, **browser) -> FakeSandboxClient:
    settings = make_settings(tmp_path, browser=browser)
    client = FakeSandboxClient()
    monkeypatch.setattr(login, "sandbox_client", client)
    monkeypatch.setattr(login, "get_settings", lambda: settings)
    monkeypatch.setattr(sessions, "sandbox_client", client)
    monkeypatch.setattr(sessions, "get_template_id", AsyncMock(return_value="browser-template"))
    return client


async def test_login_launch_routes_through_the_configured_proxy(tmp_path, monkeypatch):
    proxy = "http://172.17.0.1:8888"
    client = _runtime_with_browser(tmp_path, monkeypatch, proxy=proxy)

    await LoginWindow.open(await create_session())

    assert client.browsers[0].files["/work/session/proxy"] == proxy.encode()
    assert proxy not in (client.browsers[0].launch_command or "")


async def test_login_launch_sets_the_configured_timezone(tmp_path, monkeypatch):
    client = _runtime_with_browser(tmp_path, monkeypatch, timezone="Europe/Madrid")

    await LoginWindow.open(await create_session())

    command = client.browsers[0].launch_command or ""
    assert "TZ=Europe/Madrid" in command


async def test_login_launch_quotes_values_so_a_bad_one_cannot_inject(tmp_path, monkeypatch):
    timezone = "Europe/Madrid; rm -rf /"
    client = _runtime_with_browser(tmp_path, monkeypatch, timezone=timezone)

    await LoginWindow.open(await create_session())

    command = client.browsers[0].launch_command or ""
    assert shlex.quote(timezone) in command
    # The metacharacters survive only inside the quoted word, never as live shell.
    assert "; rm -rf /" not in command.replace(shlex.quote(timezone), "")


async def test_open_seeds_a_blank_profile_and_records_the_container(window_runtime):
    client = window_runtime
    session = await create_session()

    await LoginWindow.open(session)

    browser = client.browsers[0]
    assert "session-launch --headed >" in browser.launch_command
    state = json.loads(browser.files["/work/session/state.json"])
    assert state == {"cookies": [], "origins": []}
    assert (await LoginWindow.get_for_profile(session.id)).host_id == browser.id
    assert client.provisions == [
        {"machine": Machine(provider="docker"), "template": "browser-template", "egress": "public"}
    ]


async def test_reopening_disposes_the_previous_window(window_runtime):
    client = window_runtime
    session = await create_session()
    await LoginWindow.open(session)

    await LoginWindow.open(session)

    assert client.released == ["browser-1"]
    assert (await LoginWindow.get_for_profile(session.id)).host_id == "browser-2"


async def test_storage_state_reconnect_saves_a_profile(window_runtime):
    client = window_runtime
    session = await create_session()
    payload = b'{"cookies": [{"name": "login", "domain": "acme.example"}], "origins": []}'
    await session.save_login(payload)
    await session.mark_stale()

    await LoginWindow.open(session)
    browser = client.browsers[0]
    assert json.loads(browser.files["/work/session/state.json"]) == json.loads(payload)

    await (await LoginWindow.get_for_profile(session.id)).save(session)

    db_session().expunge_all()
    stored = await db_session().get(BrowserProfile, session.id)
    assert stored.status == BrowserSessionStatus.READY.value
    state = await BrowserState.read(db_session(), [stored], is_sign_in=True)
    assert json.loads(state) == json.loads(browser.export_payload)
    assert client.released == [browser.id]
    with pytest.raises(BrowserLoginWindowGoneError):
        await LoginWindow.get_for_profile(session.id)


async def test_failed_export_closes_the_window(window_runtime):
    client = window_runtime
    session = await create_session()
    await LoginWindow.open(session)
    client.browsers[0].export_exit_code = 1

    with pytest.raises(BrowserExportError):
        await (await LoginWindow.get_for_profile(session.id)).save(session)

    assert client.released == [client.browsers[0].id]
    with pytest.raises(BrowserLoginWindowGoneError):
        await LoginWindow.get_for_profile(session.id)


async def test_save_after_a_delete_stores_nothing(window_runtime):
    """The owner deletes the profile while its window is open. The save does not
    bring the login back."""
    session = await create_session()
    await LoginWindow.open(session)
    window_runtime.browsers[0].export_payload = json.dumps(
        {
            "cookies": [{"name": "sid", "value": "1", "domain": session.site, "path": "/"}],
            "origins": [],
        }
    ).encode()
    window = await LoginWindow.get_for_profile(session.id)
    await session.delete()

    await window.save(session)

    db_session().expunge_all()
    stored = await db_session().get(BrowserProfile, session.id)
    assert stored.deleted_at
    assert stored.status == BrowserSessionStatus.NEEDS_LOGIN.value
    state = await BrowserState.read(db_session(), [stored], is_sign_in=True)
    assert not json.loads(state)["cookies"]


async def test_cancel_then_cancel_again_reports_the_window_gone(window_runtime):
    client = window_runtime
    session = await create_session()
    await LoginWindow.open(session)

    await (await LoginWindow.get_for_profile(session.id)).cancel()

    assert client.released == [client.browsers[0].id]
    with pytest.raises(BrowserLoginWindowGoneError):
        await LoginWindow.get_for_profile(session.id)


async def test_get_for_profile_reports_a_missing_window():
    with pytest.raises(BrowserLoginWindowGoneError):
        await LoginWindow.get_for_profile("nope")


def _websocket(headers: list[tuple[bytes, bytes]]) -> WebSocket:
    async def receive():
        return {"type": "websocket.disconnect"}

    async def send(message):
        del message

    return WebSocket(
        {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": "/api/browsers/profiles/s/login-window/ws",
            "raw_path": b"/api/browsers/profiles/s/login-window/ws",
            "query_string": b"",
            "headers": headers,
            "client": ("testclient", 50000),
            "server": ("druks.test", 80),
            "subprotocols": [],
        },
        receive,
        send,
    )


async def test_websocket_identity_resolves_and_cross_origin_is_refused(druks_db, tmp_path):
    configure_settings(
        make_settings(tmp_path, identity={"mode": "header", "header": "X-Edge-Email"})
    )
    connection = _websocket(
        [
            (b"host", b"druks.test"),
            (b"origin", b"http://attacker.test"),
            (b"x-edge-email", b"operator@example.com"),
        ]
    )

    account = await require_operator(druks_db, connection)
    assert account.username == "operator@example.com"
    assert not is_same_origin(connection)


@pytest.mark.parametrize(
    ("endpoint", "host", "origin", "is_expected"),
    [
        ("", "druks.test", "https://druks.test", True),
        ("https://druks.example.com", "127.0.0.1:8000", "https://druks.example.com", True),
        ("https://druks.example.com", "druks.test", "https://druks.test", False),
    ],
)
def test_origin_matches_the_endpoint_host_else_the_host_header(
    tmp_path, endpoint, host, origin, is_expected
):
    configure_settings(make_settings(tmp_path, urls={"endpoint": endpoint}))
    connection = _websocket([(b"host", host.encode()), (b"origin", origin.encode())])

    assert is_same_origin(connection) == is_expected


async def test_websocket_bearer_is_refused(druks_db):
    connection = _websocket(
        [
            (b"host", b"druks.test"),
            (b"origin", b"http://druks.test"),
            (b"authorization", b"Bearer secret"),
        ]
    )
    with pytest.raises(HTTPException, match="never a bearer token"):
        await require_operator(druks_db, connection)
