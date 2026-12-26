import asyncio
import json
import re
import subprocess
import sys
import types
from contextlib import asynccontextmanager
from functools import partial
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps import App
from druks.browser import sessions as sessions_module
from druks.browser.enums import BrowserSessionStatus
from druks.browser.exceptions import (
    BrowserClientMissingError,
    BrowserCommandError,
    BrowserLaunchError,
    BrowserProfileNeededError,
    BrowserSessionNoAccountError,
    BrowserSessionNotReadyError,
    BrowserSessionSignedOutError,
    BrowserSessionWriterLockedError,
)
from druks.browser.models import BrowserProfile, BrowserState
from druks.browser.sessions import BrowserSession
from druks.core.subscribers import signed_out_session_goes_stale
from druks.db import db_session
from druks.redis import get_client
from druks.settings import Machine
from druks.testing import make_settings
from sqlalchemy import select


@pytest.fixture
def notebook(declared_apps):
    class Notebook(App):
        name = "notebook"
        archive = BrowserSession(site="archive.example", persist=True)
        journal = BrowserSession(site="journal.example")
        weather = BrowserSession(site="weather.example", anonymous=True)
        forms = BrowserSession(anonymous=True)
        catalog = BrowserSession(site="catalog.example", read_only=True)

    return Notebook


def state_of(site: str, value: str) -> bytes:
    """The storage state of a browser that holds one cookie, of ``site``."""
    cookie = {"name": "session", "value": value, "domain": site}
    return json.dumps({"cookies": [cookie], "origins": []}).encode()


def cookie_values(state: bytes) -> list[str]:
    return [cookie["value"] for cookie in json.loads(state)["cookies"]]


async def stored_values(profile: BrowserProfile, *, is_whole: bool = False) -> list[str]:
    """The values of the cookies of the login that the profile keeps. With ``is_whole``,
    those of the whole state of its owner."""
    return cookie_values(await BrowserState.read(db_session(), [profile], is_sign_in=is_whole))


class FakeListener:
    is_closed = False

    def get_port(self):
        return 43987

    def close(self):
        self.is_closed = True


class FakeBrowser:
    def __init__(self):
        self.files = {}
        self.commands = []
        self.launch_exit = 0
        self.export_exit = 0
        self.listener = None

    async def exec(self, command, *, timeout=None):
        self.commands.append(command)
        if command[:2] == ["/work/session/session-state", "export"]:
            self.files["/work/session/out/state.json"] = state_of(
                "archive.example", "exported-state"
            )
            return subprocess.CompletedProcess(command, self.export_exit, "", "export stderr")
        return subprocess.CompletedProcess(command, self.launch_exit, "", "launch stderr")

    async def upload_file(self, *, local, remote, mode=0o600):
        self.files[remote] = local.read_bytes()

    async def write_secret(self, *, remote, secret, mode=0o600):
        self.files[remote] = secret.encode()

    async def download(self, *, remote, local):
        local.write_bytes(self.files[remote])

    async def forward_local_port(self, remote_port):
        self.forwarded_port = remote_port
        self.listener = FakeListener()
        return self.listener


@pytest.fixture
async def person(druks_db):
    """The account that the borrows of a test run for, as a run's account is."""
    account = await Account.get_or_create(druks_db, "person@example.com")
    token = current_account_id.set(account.id)
    yield account
    current_account_id.reset(token)


@pytest.fixture
def borrow(person, tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(sessions_module, "get_settings", lambda: settings)
    browser = FakeBrowser()

    @asynccontextmanager
    async def ephemeral(*, machine, template, egress):
        browser.machine = machine
        browser.template = template
        browser.egress = egress
        try:
            yield browser
        finally:
            browser.is_released = True

    monkeypatch.setattr(
        sessions_module, "sandbox_client", type("Client", (), {"ephemeral": ephemeral})
    )
    monkeypatch.setattr(
        sessions_module, "get_template_id", AsyncMock(return_value="browser-template")
    )
    return browser


async def stored_profile(
    declaration: BrowserSession,
    value: str = "stored-state",
    *,
    account_id: str = "",
    is_shared: bool = False,
    is_read_only: bool = False,
) -> BrowserProfile:
    """A signed-in profile for the declaration's site, of the current account
    unless another is named. A shared profile has no account."""
    account = None
    if not is_shared:
        account = await db_session().get(Account, account_id or current_account_id.get())
    profile = await BrowserProfile.create(
        db_session(), account=account, site=declaration.site, is_read_only=is_read_only
    )
    await profile.store_payload(state_of(declaration.site, value))
    return profile


async def list_profiles() -> list[BrowserProfile]:
    return list(await db_session().scalars(select(BrowserProfile)))


async def writer_locks() -> list[bytes]:
    return await get_client().keys("browser_profile:*")


def test_declaration_carries_the_app_namespace(notebook):
    assert notebook.archive.name == "notebook.archive"
    assert notebook.journal.name == "notebook.journal"


async def test_status_reads_the_profile_and_writes_nothing(person, notebook):
    """A page reads where the profile stands: Needs login while the account has
    no profile, then the profile's own state."""
    assert await notebook.journal.get_status() == BrowserSessionStatus.NEEDS_LOGIN
    assert await notebook.weather.get_status() == BrowserSessionStatus.ANONYMOUS
    assert not await list_profiles()

    await (await stored_profile(notebook.journal)).mark_stale()

    assert await notebook.journal.get_status() == BrowserSessionStatus.STALE


async def test_get_status_does_not_load_the_payload(person, notebook, monkeypatch):
    """A page asks where the profile stands. The payload stays on the row."""
    await stored_profile(notebook.journal, "stored-profile")
    statements: list[str] = []
    original = type(db_session()).scalar

    async def capture(self, statement, *args, **kwargs):
        statements.append(str(statement.compile(compile_kwargs={"literal_binds": False})))
        return await original(self, statement, *args, **kwargs)

    monkeypatch.setattr(type(db_session()), "scalar", capture)

    assert await notebook.journal.get_status() == BrowserSessionStatus.READY
    assert statements
    assert not any(re.search(r"\bpayload\b", sql) for sql in statements)


async def test_borrow_yields_a_tunneled_cdp_url(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.journal)

    async with notebook.journal.cdp() as cdp_url:
        assert cdp_url == "http://127.0.0.1:43987"

    assert browser.forwarded_port == 9222
    assert browser.machine == Machine(provider="docker")
    assert browser.template == "browser-template"
    assert browser.egress == "public"
    assert cookie_values(browser.files["/work/session/state.json"]) == ["stored-state"]
    launch_script = browser.commands[0][2]
    assert "session-launch --headed >/work/session/launch.log" in launch_script
    assert "DRUKS_BROWSER_CLIENT" not in launch_script
    assert "DRUKS_BROWSER_READ_ONLY" not in launch_script
    assert not await writer_locks()
    assert (await list_profiles())[0].last_used_at


async def test_read_only_borrow_launches_behind_the_get_fence(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.catalog)

    async with notebook.catalog.cdp():
        pass

    assert "DRUKS_BROWSER_READ_ONLY=1" in browser.commands[0][2]


async def test_read_only_profile_launches_behind_the_get_fence(borrow, notebook):
    """The profile's Read only switch fences a declaration that has no read_only."""
    browser = borrow
    await stored_profile(notebook.journal, is_read_only=True)

    async with notebook.journal.cdp():
        pass

    assert "DRUKS_BROWSER_READ_ONLY=1" in browser.commands[0][2]


async def test_headless_declaration_launches_headless(borrow):
    browser = borrow
    quiet = BrowserSession(site="journal.example")
    quiet.headless = True
    quiet.name = "notebook.quiet"
    await stored_profile(quiet)

    async with quiet.cdp():
        pass

    assert "session-launch --headless >" in browser.commands[0][2]


async def test_borrow_launch_routes_through_the_proxy_when_the_scope_is_all(
    borrow, notebook, tmp_path, monkeypatch
):
    browser = borrow
    proxy = "http://172.17.0.1:8888"
    settings = make_settings(
        tmp_path,
        browser={"proxy": proxy, "proxy_scope": "all", "timezone": "Europe/Madrid"},
    )
    monkeypatch.setattr(sessions_module, "get_settings", lambda: settings)
    await stored_profile(notebook.journal)

    async with notebook.journal.cdp():
        pass

    assert browser.files["/work/session/proxy"] == proxy.encode()
    command = browser.commands[0][2]
    assert proxy not in command
    assert "TZ=Europe/Madrid" in command


async def test_borrow_launch_keeps_the_box_ip_under_the_login_scope(
    borrow, notebook, tmp_path, monkeypatch
):
    browser = borrow
    settings = make_settings(
        tmp_path, browser={"proxy": "http://172.17.0.1:8888", "timezone": "Europe/Madrid"}
    )
    monkeypatch.setattr(sessions_module, "get_settings", lambda: settings)
    await stored_profile(notebook.journal)

    async with notebook.journal.cdp():
        pass

    assert "/work/session/proxy" not in browser.files
    assert "TZ=" not in browser.commands[0][2]


async def test_persisting_borrow_locks_exports_and_stores(borrow, notebook):
    browser = borrow
    row = await stored_profile(notebook.archive)

    async with notebook.archive.cdp():
        assert await writer_locks()

    assert not await writer_locks()
    assert browser.commands[-1] == ["/work/session/session-state", "export"]
    db_session().expunge_all()
    stored = await db_session().get(BrowserProfile, row.id)
    assert await stored_values(stored) == ["exported-state"]


async def test_persisting_borrow_stores_nothing_after_a_delete(borrow, notebook):
    """The owner deletes the profile while a borrow holds it. The borrow's
    write-back does not bring the state back."""
    row = await stored_profile(notebook.archive)

    async with notebook.archive.cdp():
        await row.delete()

    db_session().expunge_all()
    stored = await db_session().get(BrowserProfile, row.id)
    assert stored.deleted_at
    assert not await stored_values(stored, is_whole=True)


async def test_persisting_borrow_refuses_a_second_writer(borrow, notebook):
    browser = borrow
    row = await stored_profile(notebook.archive)
    await get_client().set(f"browser_profile:{row.id}", "other")

    with pytest.raises(BrowserSessionWriterLockedError):
        async with notebook.archive.cdp():
            pass

    assert browser.commands == []


async def test_borrow_with_no_profile_asks_for_a_login_and_writes_nothing(borrow, notebook):
    browser = borrow

    with pytest.raises(BrowserSessionNotReadyError, match="No browser profile for 'journal"):
        async with notebook.journal.cdp():
            pass

    assert not await list_profiles()
    assert browser.commands == []


async def test_each_person_borrows_their_own_profile(borrow, notebook, person):
    """Two people have a profile for one site. A borrow of each gets its own."""
    browser = borrow
    other_account = await Account.get_or_create(db_session(), "other@example.com")
    await stored_profile(notebook.journal, "other-state", account_id=other_account.id)
    await stored_profile(notebook.journal, "own-state")

    async with notebook.journal.cdp():
        pass

    assert cookie_values(browser.files["/work/session/state.json"]) == ["own-state"]


async def test_another_person_s_profile_lends_no_login(borrow, notebook):
    browser = borrow
    other_account = await Account.get_or_create(db_session(), "other@example.com")
    await stored_profile(notebook.journal, account_id=other_account.id)

    with pytest.raises(BrowserSessionNotReadyError, match="No browser profile for 'journal"):
        async with notebook.journal.cdp():
            pass

    assert browser.commands == []


async def test_a_person_with_no_profile_borrows_the_shared_profile(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.journal, "shared-state", is_shared=True)

    async with notebook.journal.cdp():
        pass

    assert cookie_values(browser.files["/work/session/state.json"]) == ["shared-state"]


async def test_a_stale_own_profile_does_not_fall_back_to_the_shared_one(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.journal, is_shared=True)
    await (await stored_profile(notebook.journal)).mark_stale()

    with pytest.raises(BrowserSessionNotReadyError, match="'journal.example' is stale"):
        async with notebook.journal.cdp():
            pass

    assert browser.commands == []


async def test_an_own_profile_with_no_login_yet_names_its_owner(borrow, person, notebook):
    await BrowserProfile.create(
        db_session(), account=person, site="journal.example", is_read_only=True
    )

    with pytest.raises(BrowserSessionNotReadyError, match="Nobody has signed in to the browser"):
        async with notebook.journal.cdp():
            pass


async def test_a_deleted_profile_lends_no_login(borrow, notebook):
    await (await stored_profile(notebook.journal)).delete()

    with pytest.raises(BrowserSessionNotReadyError, match="No browser profile for 'journal"):
        async with notebook.journal.cdp():
            pass


async def test_borrow_with_no_account_starts_no_browser(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.journal)
    current_account_id.set(None)

    with pytest.raises(BrowserSessionNoAccountError):
        async with notebook.journal.cdp():
            pass

    assert browser.commands == []


async def test_lookup_serves_subdomains_and_the_longest_site_wins(person):
    """A profile for a site serves its subdomains, never its parent."""
    profile = await BrowserProfile.create(
        db_session(), account=person, site="Journal.Example", is_read_only=True
    )

    for host, found in (
        ("journal.example", profile),
        ("www.journal.example", profile),
        ("example", None),
    ):
        assert await BrowserProfile.lookup(db_session(), account=person, host=host) is found

    deeper = await BrowserProfile.create(
        db_session(), account=person, site="www.journal.example", is_read_only=True
    )
    assert (
        await BrowserProfile.lookup(db_session(), account=person, host="www.journal.example")
        is deeper
    )


async def test_launch_failure_raises_and_releases_the_lock(borrow, notebook):
    browser = borrow
    await stored_profile(notebook.archive)
    browser.launch_exit = 1

    with pytest.raises(BrowserLaunchError, match="launch stderr"):
        async with notebook.archive.cdp():
            pass

    assert not await writer_locks()


async def test_signed_out_borrow_stamps_the_session_and_stores_nothing(borrow, notebook):
    """The app raises through the borrow when the site bounced the login:
    the door stamps which session bounced, and the dead state is never stored."""
    browser = borrow
    row = await stored_profile(notebook.archive, "live-state")

    with pytest.raises(BrowserSessionSignedOutError) as caught:
        async with notebook.archive.cdp():
            raise BrowserSessionSignedOutError("the site bounced the login")

    assert caught.value.profile_id == row.id
    db_session().expunge_all()
    assert await stored_values(await db_session().get(BrowserProfile, row.id)) == ["live-state"]
    assert len(browser.commands) == 1
    assert not await writer_locks()  # the writer lock released on the way out


async def test_the_agent_of_a_person_s_workflow_needs_an_allow_for_each_workflow(borrow, notebook):
    browser = borrow
    profile = await stored_profile(notebook.journal)

    with pytest.raises(BrowserProfileNeededError) as caught:
        async with notebook.journal._borrow(workflow="notebook.read"):
            pass

    error = caught.value
    assert (error.profile_id, error.site, error.is_ready) == (
        profile.id,
        "journal.example",
        True,
    )
    assert browser.commands == []

    await profile.allow("notebook.read")
    # Each later start of the workflow borrows with no question.
    for _ in range(2):
        async with notebook.journal._borrow(workflow="notebook.read"):
            pass
    assert cookie_values(browser.files["/work/session/state.json"]) == ["stored-state"]

    with pytest.raises(BrowserProfileNeededError):
        async with notebook.journal._borrow(workflow="notebook.send"):
            pass
    await profile.allow("notebook.send")
    assert profile.workflows == ["notebook.read", "notebook.send"]


@pytest.mark.parametrize("has_shared_profile", [False, True])
async def test_the_agent_of_a_person_s_workflow_gets_a_profile_to_sign_in_to(
    borrow, person, notebook, has_shared_profile
):
    """With no Ready profile for the site, the person gets a profile of their own. The
    shared profile that nobody signed in to stays as it is."""
    if has_shared_profile:
        await BrowserProfile.create(
            db_session(), account=None, site="journal.example", is_read_only=True
        )

    with pytest.raises(BrowserProfileNeededError) as caught:
        async with notebook.journal._borrow(workflow="notebook.read"):
            pass

    own_profile = await BrowserProfile.lookup(db_session(), account=person, host="journal.example")
    assert (own_profile.account_id, own_profile.site, own_profile.is_ready) == (
        person.id,
        "journal.example",
        False,
    )
    assert (caught.value.profile_id, caught.value.is_ready) == (own_profile.id, False)
    assert borrow.commands == []


async def test_the_agent_of_a_person_s_workflow_borrows_the_shared_profile_with_no_allow(
    borrow, notebook
):
    profile = await stored_profile(notebook.journal, "shared-state", is_shared=True)

    async with notebook.journal._borrow(workflow="notebook.read"):
        pass

    assert cookie_values(borrow.files["/work/session/state.json"]) == ["shared-state"]
    assert await list_profiles() == [profile]


async def test_a_sign_out_in_a_person_s_workflow_asks_for_a_new_sign_in(borrow, notebook):
    profile = await stored_profile(notebook.journal)
    await profile.allow("notebook.read")

    with pytest.raises(BrowserProfileNeededError) as caught:
        async with notebook.journal._borrow(workflow="notebook.read"):
            raise BrowserSessionSignedOutError("the site bounced the login")

    assert (caught.value.profile_id, caught.value.is_ready) == (profile.id, False)
    assert profile.status == BrowserSessionStatus.STALE.value


async def test_anonymous_borrow_needs_no_login(borrow, notebook):
    """An anonymous borrow works with no sign-in: the browser opens on a blank
    profile, and Druks writes no row."""
    browser = borrow

    async with notebook.weather.cdp() as cdp_url:
        assert cdp_url == "http://127.0.0.1:43987"

    assert sorted(browser.files) == [
        "/work/session/session-launch",
        "/work/session/session-state",
    ]
    assert len(browser.commands) == 1
    assert not await writer_locks()  # no writer lock: nothing to serialize
    assert not await list_profiles()


async def test_a_borrow_with_no_site_opens_each_host_from_the_box_ip(
    borrow, notebook, tmp_path, monkeypatch
):
    browser = borrow
    settings = make_settings(
        tmp_path,
        browser={"proxy": "http://172.17.0.1:8888", "proxy_scope": "all", "timezone": "UTC"},
    )
    monkeypatch.setattr(sessions_module, "get_settings", lambda: settings)

    async with notebook.forms.pinchtab():
        pass

    launch_script = browser.commands[0][2]
    assert "DRUKS_BROWSER_SITE='*'" in launch_script
    # Only the rules of the container keep this browser on public addresses, and a
    # proxy is outside them.
    assert "/work/session/proxy" not in browser.files
    assert "TZ=" not in launch_script


def test_a_session_with_no_site_fails_at_class_definition_unless_it_is_anonymous():
    with pytest.raises(ValueError, match="has no site"):
        BrowserSession(headless=True)


def test_anonymous_with_persist_fails_at_class_definition():
    with pytest.raises(ValueError, match="anonymous=True, persist=True"):
        BrowserSession(site="archive.example", anonymous=True, persist=True)


async def test_signed_out_in_an_anonymous_borrow_marks_nothing(borrow, notebook):
    """The run still fails under the signed-out reason, but there is no profile
    to go stale: the error names none."""
    with pytest.raises(BrowserSessionSignedOutError) as caught:
        async with notebook.weather.cdp():
            raise BrowserSessionSignedOutError("the target bounced the borrow")

    assert caught.value.profile_id == ""
    await signed_out_session_goes_stale(profile_id=caught.value.profile_id)


async def test_signed_out_leaves_a_deleted_profile_as_it_is(borrow, notebook):
    profile = await stored_profile(notebook.journal)
    await profile.delete()

    await signed_out_session_goes_stale(profile_id=profile.id)

    assert profile.status == BrowserSessionStatus.READY.value


async def test_signed_out_marks_only_the_profile_that_the_borrow_used(borrow, notebook):
    """A run of a person with no profile bounces on the shared profile. That profile
    goes stale; another person's private profile for the site does not."""
    bystander = await Account.get_or_create(db_session(), "bystander@example.com")
    shared_profile = await stored_profile(notebook.journal, is_shared=True)
    private = await stored_profile(notebook.journal, account_id=bystander.id)

    with pytest.raises(BrowserSessionSignedOutError) as caught:
        async with notebook.journal.cdp():
            raise BrowserSessionSignedOutError("the site bounced the login")
    await signed_out_session_goes_stale(profile_id=caught.value.profile_id)

    assert shared_profile.status == BrowserSessionStatus.STALE.value
    assert private.status == BrowserSessionStatus.READY.value


async def test_playwright_yields_the_logged_in_context(borrow, notebook, monkeypatch):

    await stored_profile(notebook.journal)
    seen = {}
    logged_in_context = object()

    class Connection:
        contexts = [logged_in_context]

        async def close(self):
            seen["closed"] = True

    class Chromium:
        async def connect_over_cdp(self, url):
            seen["url"] = url
            return Connection()

    @asynccontextmanager
    async def fake_playwright():
        yield types.SimpleNamespace(chromium=Chromium())

    playwright_module = types.ModuleType("playwright.async_api")
    playwright_module.async_playwright = fake_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", playwright_module)

    async with notebook.journal.playwright() as context:
        assert context is logged_in_context

    assert seen == {"url": "http://127.0.0.1:43987", "closed": True}


async def test_playwright_waits_for_a_late_default_context(borrow, notebook, monkeypatch):

    await stored_profile(notebook.journal)
    logged_in_context = object()

    class Connection:
        def __init__(self):
            self.looks = 0

        @property
        def contexts(self):
            self.looks += 1
            return [logged_in_context] if self.looks > 2 else []

        async def close(self):
            pass

    class Chromium:
        async def connect_over_cdp(self, url):
            del url
            return Connection()

    @asynccontextmanager
    async def fake_playwright():
        yield types.SimpleNamespace(chromium=Chromium())

    playwright_module = types.ModuleType("playwright.async_api")
    playwright_module.async_playwright = fake_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", playwright_module)

    async with notebook.journal.playwright() as context:
        assert context is logged_in_context


async def test_playwright_cdp_attach_timeout_is_a_launch_error(borrow, notebook, monkeypatch):

    await stored_profile(notebook.journal)

    class Chromium:
        async def connect_over_cdp(self, url):
            del url
            await asyncio.sleep(60)

    @asynccontextmanager
    async def fake_playwright():
        yield types.SimpleNamespace(chromium=Chromium())

    playwright_module = types.ModuleType("playwright.async_api")
    playwright_module.async_playwright = fake_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", playwright_module)
    monkeypatch.setattr(sessions_module, "CDP_CONNECT_TIMEOUT_SECONDS", 0.01)

    with pytest.raises(BrowserLaunchError, match="timed out attaching"):
        async with notebook.journal.playwright():
            pass


async def test_playwright_without_the_dependency_names_the_fix(borrow, notebook, monkeypatch):

    await stored_profile(notebook.journal)
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)

    with pytest.raises(BrowserClientMissingError, match="Add playwright"):
        async with notebook.journal.playwright():
            pass


@pytest.fixture
def bridge_requests(monkeypatch):
    """The requests the PinchTab bridge receives through the forward."""
    requests = []
    replies = {
        "/navigate": {
            "json": {"tabId": "tab-1", "url": "https://journal.example/notes", "title": "Notes"}
        },
        "/evaluate": {"json": {"result": ["first", "second"]}},
        "/text": {"json": {"text": "Field notes"}},
        "/snapshot": {"text": 'e1:link "More"\n'},
        "/action": {"json": {"success": True}},
    }

    def answer(request):
        requests.append(request)
        return httpx.Response(200, **replies[request.url.path])

    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    return requests


async def test_pinchtab_drives_one_tab_through_the_bridge(borrow, bridge_requests, notebook):
    browser = borrow
    await stored_profile(notebook.journal)

    async with notebook.journal.pinchtab() as pinchtab:
        await pinchtab.navigate("https://journal.example/notes")
        assert await pinchtab.evaluate("[...document.links].map((link) => link.href)") == [
            "first",
            "second",
        ]
        assert await pinchtab.text() == "Field notes"
        assert await pinchtab.snapshot() == 'e1:link "More"\n'
        assert await pinchtab.action("click", ref="e1") == {"success": True}

    launch_script = browser.commands[0][2]
    assert "DRUKS_BROWSER_CLIENT=pinchtab" in launch_script
    assert "DRUKS_BROWSER_RECORDED" not in launch_script
    assert "DRUKS_BROWSER_SITE=journal.example" in launch_script
    token = re.search(r"DRUKS_BROWSER_CLIENT_TOKEN=(\S+)", launch_script).group(1)
    assert {request.headers["authorization"] for request in bridge_requests} == {f"Bearer {token}"}
    assert browser.forwarded_port == 9867
    _, navigate, evaluate, _, snapshot, action = bridge_requests
    assert json.loads(navigate.content) == {"url": "https://journal.example/notes"}
    assert json.loads(evaluate.content) == {
        "expression": "[...document.links].map((link) => link.href)",
        "awaitPromise": True,
    }
    assert snapshot.url.params["format"] == "compact"
    assert json.loads(action.content) == {"kind": "click", "ref": "e1"}
    assert browser.listener.is_closed
    assert browser.is_released


async def test_a_refused_command_raises_with_the_bridge_reason(borrow, notebook, monkeypatch):
    def refuse(request):
        return httpx.Response(500, json={"error": "evaluate: ReferenceError: x is not defined"})

    transport = httpx.MockTransport(refuse)
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    await stored_profile(notebook.journal)

    async with notebook.journal.pinchtab() as pinchtab:
        with pytest.raises(BrowserCommandError, match="evaluate failed: .*ReferenceError"):
            await pinchtab.evaluate("x.length")


async def test_failed_attachment_leaves_no_borrow(borrow, notebook):
    browser = borrow
    browser.launch_exit = 1
    await stored_profile(notebook.archive)

    with pytest.raises(BrowserLaunchError, match="launch stderr"):
        async with notebook.archive.pinchtab():
            pass

    assert not browser.listener
    assert browser.is_released
    assert not await writer_locks()


async def test_cancelled_pinchtab_borrow_releases_everything(borrow, bridge_requests, notebook):
    browser = borrow
    await stored_profile(notebook.archive)

    with pytest.raises(asyncio.CancelledError):
        async with notebook.archive.pinchtab():
            assert await writer_locks()
            raise asyncio.CancelledError

    assert browser.listener.is_closed
    assert browser.is_released
    assert not await writer_locks()
    assert len(browser.commands) == 1
