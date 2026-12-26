import asyncio
import secrets
import shlex
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.browser.constants import (
    CDP_CONNECT_TIMEOUT_SECONDS,
    EACH_HOST,
    SESSION_EXPORT_TIMEOUT_SECONDS,
    SESSION_LAUNCH_TIMEOUT_SECONDS,
)
from druks.browser.enums import BrowserClient, BrowserSessionStatus
from druks.browser.exceptions import (
    BrowserClientMissingError,
    BrowserExportError,
    BrowserLaunchError,
    BrowserProfileNeededError,
    BrowserSessionNoAccountError,
    BrowserSessionNotReadyError,
    BrowserSessionSignedOutError,
    BrowserSessionWriterLockedError,
)
from druks.browser.models import BrowserProfile, BrowserState
from druks.browser.pinchtab import PinchTab
from druks.db import atomic, db_session
from druks.exceptions import LockHeldError
from druks.locks import lock
from druks.models import Base
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.templates import get_template_id
from druks.settings import get_settings

SESSION_ROOT = "/work/session"
CDP_PORT = 9222


async def _playwright_context(connection, name: str):
    """The default context a borrow drives. Playwright-launched Chrome has it
    immediately; a raw debugger sometimes advertises it a beat late."""
    if connection.contexts:
        return connection.contexts[0]
    for _ in range(50):
        await asyncio.sleep(0.1)
        if connection.contexts:
            return connection.contexts[0]
    raise BrowserLaunchError(name, "Chrome opened without a browser context")


@dataclass
class BrowserSession:
    """A site whose browser profile the app's runs borrow.

    Declared on the App class — ``atlas = BrowserSession(site="atlas.example")``.
    A person signs in to the site once, in a browser profile of their own; a
    workflow then borrows the logged-in browser of its run's account::

        async with FieldNotes.atlas.playwright() as browser:
            page = await browser.new_page()
            await page.goto("https://atlas.example/species")

    A session with no site, ``BrowserSession()``, opens each public address.
    """

    # Browsers run in containers on the Druks box, whatever provider the
    # installation uses.
    sandbox: ClassVar[Sandbox] = Sandbox(setup="sandboxes/browser.sh", provider="docker")
    site: str | None = None
    # Write the browser state back after each borrow — for sites that rotate
    # cookies on use, where a never-updated login ages out.
    persist: bool = False
    # Opt-in optimization for sites that don't fingerprint headless chromium.
    headless: bool = False
    # Every borrow drops each request that is not a GET, in the browser, as a
    # profile with Read only on does. The login window is unaffected.
    read_only: bool = False
    # ``name`` is ``<app>.<attribute>``; ``app`` is the name of that App.
    # __set_name__ reads both from the class.
    name: str = field(init=False, default="")
    app: str = field(init=False, default="")

    def __post_init__(self) -> None:
        if self.persist and not self.site:
            raise ValueError(
                "BrowserSession(persist=True) has no site, so it has no profile to keep "
                "the state. Give site=, or remove persist=True."
            )

    def __set_name__(self, owner: type, attribute: str) -> None:
        self.name = f"{owner.name}.{attribute}"
        self.app = owner.name
        owner.browser_sessions.register(self)

    @property
    def is_multi_site(self) -> bool:
        """Whether the session has no site. The browser of its agent then opens each
        site, with the logins that its person allowed."""
        return not self.site

    async def get_status(self) -> BrowserSessionStatus:
        """Where the profile that a borrow would get stands: READY to borrow,
        STALE after a run found it signed out, NEEDS_LOGIN before the first
        sign-in or with no profile. A session with no site has no profile, and it is
        always READY. Does not load the stored profile."""
        if not self.site:
            return BrowserSessionStatus.READY
        if profile := await self._get_profile():
            return BrowserSessionStatus(profile.status)
        return BrowserSessionStatus.NEEDS_LOGIN

    async def _get_profile(self) -> BrowserProfile | None:
        """The profile that a borrow gets: the current account's own
        profile for the site, else the shared one. A run's account is current
        in its body, a caller's in its request."""
        if account_id := current_account_id.get():
            account = await db_session().get(Account, account_id)
            return await BrowserProfile.lookup(db_session(), account=account, host=self.site)
        raise BrowserSessionNoAccountError(self.name)

    @asynccontextmanager
    async def cdp(self):
        """A browser carrying the session's profile (blank for a session with no
        site), reachable at the yielded CDP url for the length of the
        block. The browser lives in its own container on the druks box and
        dies with the block; a persisting session is exported and stored
        back first."""
        async with self._borrow() as (browser, _):
            listener = await browser.forward_local_port(CDP_PORT)
            try:
                yield f"http://127.0.0.1:{listener.get_port()}"
            finally:
                listener.close()

    @asynccontextmanager
    async def pinchtab(self):
        """The logged-in browser, driven through a PinchTab bridge that Druks
        starts beside Chrome for the block. The bridge opens only the
        session's site. With no site, it opens each public address."""
        token = secrets.token_urlsafe(32)
        async with (
            self._borrow(client=BrowserClient.PINCHTAB, token=token) as (browser, _),
            PinchTab.connect(browser, token) as pinchtab,
        ):
            yield pinchtab

    @asynccontextmanager
    async def playwright(self):
        """The logged-in browser context, driven with playwright — the usual
        door. The login lives in this context, so pages opened on it
        (``await browser.new_page()``) are signed in. Playwright comes from
        the app's own dependencies; ``cdp()`` yields the raw url for any
        other client."""
        try:
            import playwright.async_api as playwright_api  # pyright: ignore[reportMissingImports]
        except ModuleNotFoundError as error:
            raise BrowserClientMissingError(self.name) from error
        async with self.cdp() as cdp_url, playwright_api.async_playwright() as driver:
            try:
                connection = await asyncio.wait_for(
                    driver.chromium.connect_over_cdp(cdp_url),
                    timeout=CDP_CONNECT_TIMEOUT_SECONDS,
                )
            except TimeoutError as error:
                raise BrowserLaunchError(
                    self.site or self.name, "timed out attaching to Chrome over CDP"
                ) from error
            try:
                yield await _playwright_context(connection, self.site or self.name)
            finally:
                await connection.close()

    async def _ready_profile(self, workflow: str | None) -> BrowserProfile:
        """The Ready profile that a borrow gets. Raises when there is none. With
        ``workflow``, a profile of the person also needs the Allow of that person for the
        workflow."""
        profile = await self._get_profile()
        # The shared profile belongs to no person, so it needs no Allow.
        if workflow and not (profile and profile.is_shared and profile.is_ready):
            # The person signs in to a profile of their own, as from the card of a chat.
            account = await db_session().get(Account, current_account_id.get())
            # The session of a step commits only a statement, and the error below rolls
            # the rest back. The question of the workflow names this profile.
            async with atomic():
                profile = await BrowserProfile.get_or_create_own(
                    db_session(), account=account, host=self.site
                )
            if not profile.is_ready or workflow not in profile.workflows:
                raise BrowserProfileNeededError(profile.id, profile.site, is_ready=profile.is_ready)
        if profile and profile.is_ready:
            return profile
        raise BrowserSessionNotReadyError(self.site, profile and profile.status)

    @asynccontextmanager
    async def _borrow(
        self,
        *,
        client: BrowserClient | None = None,
        token: str = "",
        is_recorded: bool = False,
        workflow: str | None = None,
    ):
        """The launched browser container and its profile, which a session with no site
        has not. ``client`` starts beside Chrome and answers only ``token``. ``workflow`` is
        the kind of a workflow with a person behind it, when its agent borrows: a profile of
        that person then needs the Allow of the person for the workflow."""
        profile = await self._ready_profile(workflow) if self.site else None
        writer_lock = AsyncExitStack()
        if self.persist:
            try:
                await writer_lock.enter_async_context(
                    lock(f"browser_profile:{profile.id}", blocking=False)
                )
            except LockHeldError as error:
                raise BrowserSessionWriterLockedError(self.site) from error
        async with writer_lock:
            # A borrow that saves its state leaves what a sign-in after this time wrote.
            loaded_at = Base.utc_now()
            is_read_only = self.read_only or bool(profile and profile.is_read_only)
            env, proxy = get_launch_options(
                self.site,
                client=client,
                token=token,
                read_only=is_read_only,
                is_recorded=is_recorded,
            )
            template = await get_template_id(self.sandbox)
            async with sandbox_client.ephemeral(
                machine=self.sandbox.get_machine(), template=template, egress="public"
            ) as browser:
                await launch(
                    browser,
                    self.site or self.name,
                    [profile] if profile else [],
                    headless=self.headless,
                    env=env,
                    proxy=proxy,
                )
                if profile:
                    await profile.mark_used()
                try:
                    yield browser, profile
                except BrowserSessionSignedOutError as error:
                    if workflow and profile and not profile.is_shared:
                        # The person of the workflow signs in again, and then the step
                        # runs again.
                        await profile.mark_stale()
                        raise BrowserProfileNeededError(
                            profile.id, profile.site, is_ready=False
                        ) from error
                    # The app says the login bounced; only the door knows
                    # which profile that was. The run machinery does the rest.
                    if profile:
                        error.profile_id = profile.id
                    raise
                if self.persist:
                    storage_state = await export_state(browser, self.site)
                    # The session of a step commits after each statement, and a commit
                    # drops the locks of the save.
                    async with atomic():
                        await profile.update_login(storage_state, loaded_at=loaded_at)


def get_launch_options(
    site: str | None,
    *,
    client: BrowserClient | None,
    token: str,
    read_only: bool,
    is_recorded: bool,
) -> tuple[dict[str, str], str]:
    """The launcher's environment and proxy for a borrowed browser. ``client``
    starts beside Chrome and answers only ``token``. It opens only ``site``, or each
    public address when there is none. A browser with no site uses no proxy. The
    browser of a chat or of a step of a workflow names ``EACH_HOST`` as its site: it
    opens each public address, and it uses the proxy as the browser of a site does. A
    recorded browser records the screen while the agent works."""
    env: dict[str, str] = {}
    if client:
        env["DRUKS_BROWSER_CLIENT"] = client
        env["DRUKS_BROWSER_CLIENT_TOKEN"] = token
        env["DRUKS_BROWSER_SITE"] = site or EACH_HOST
    if is_recorded:
        env["DRUKS_BROWSER_RECORDED"] = "1"
    if read_only:
        env["DRUKS_BROWSER_READ_ONLY"] = "1"
    settings = get_settings()
    proxy = ""
    # With no site, only the rules of the container keep the browser on public
    # addresses, and they do not see what a proxy reaches. The browser of a chat and
    # that of a step of a manifest file hold logins, and a site must see a login from
    # the IP of its sign-in. So each names EACH_HOST and uses the proxy.
    if site and settings.browser.proxy_scope == "all":
        env["TZ"] = settings.browser.timezone
        proxy = settings.browser.proxy.get_secret_value()
    return env, proxy


async def open_browser(
    name: str | None,
    profiles: list[BrowserProfile],
    *,
    env: dict[str, str],
    proxy: str,
    headless: bool = False,
    lease_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
    is_sign_in: bool = False,
) -> str:
    """Start a browser with the login of each profile that no block holds, for a web
    request or a tool call, and return its host id. The profiles have one owner.
    ``name`` is the site of the browser. An agent can open each site. The caller
    releases the host, and Drukbox reaps it after ``lease_seconds``. A request is not a
    run, so it does not wait for a template build. By default it runs headed, as the
    sign-in window does. A site that sees one login from a headed and a headless
    browser can sign it out. With ``is_sign_in``, the browser is the window of a
    sign-in, and it gets the whole state of the owner."""
    try:
        template = await get_template_id(BrowserSession.sandbox, wait=False)
        browser = await sandbox_client.provision(
            machine=BrowserSession.sandbox.get_machine(),
            template=template,
            egress="public",
            lease_seconds=lease_seconds,
        )
    except Exception as error:
        raise BrowserLaunchError(name, str(error)) from error
    try:
        await launch(
            browser,
            name,
            profiles,
            headless=headless,
            env=env,
            proxy=proxy,
            is_sign_in=is_sign_in,
        )
    except BaseException:
        await sandbox_client.release(host_id=browser.id)
        raise
    finally:
        await browser.aclose()
    return browser.id


async def _convert_profile_directory(browser, profile: BrowserProfile) -> None:
    """Move a login that Druks saved as a Chrome profile directory to the state of its
    owner. It happens the first time that a browser needs the login: a browser in the
    container reads the state out of the directory, and the profile stores its part
    of that state in place of the directory."""
    # Another browser can read the directory after this row was read. The directory
    # holds the state of the last sign-in to the profile.
    await profile.session.refresh(profile, ["profile_directory", "last_refreshed_at"])
    if not profile.profile_directory:
        return
    state_path = f"{SESSION_ROOT}/{profile.id}.json"
    with tempfile.TemporaryDirectory(prefix="druks-browser-") as staging:
        local_path = Path(staging) / "state"
        local_path.write_bytes(profile.profile_directory.decrypt())
        await browser.upload_file(local=local_path, remote=f"{SESSION_ROOT}/{profile.id}.tar.gz")
        converted = await browser.exec(
            [f"{SESSION_ROOT}/session-state", "convert", profile.id],
            timeout=SESSION_EXPORT_TIMEOUT_SECONDS,
        )
        if converted.returncode:
            raise BrowserLaunchError(profile.site, converted.stderr.strip())
        await browser.download(remote=state_path, local=local_path)
        # The file holds the state of each site of the directory, and the browser of
        # an agent gets only the sites of its profiles.
        await browser.exec(["rm", state_path], timeout=SESSION_EXPORT_TIMEOUT_SECONDS)
        # The session of a step commits after each statement, and a commit drops the
        # locks of the save.
        async with atomic():
            await profile.update_login(local_path.read_bytes(), loaded_at=profile.last_refreshed_at)


async def _upload_state(
    browser, name: str, profiles: list[BrowserProfile], *, is_sign_in: bool = False
) -> None:
    """Put the storage state of the logins of ``profiles`` in the container, as the
    file ``name``. The script that reads the file deletes it."""
    for profile in profiles:
        await _convert_profile_directory(browser, profile)
    state = await BrowserState.read(profiles[0].session, profiles, is_sign_in=is_sign_in)
    with tempfile.TemporaryDirectory(prefix="druks-browser-") as staging:
        local_path = Path(staging) / name
        local_path.write_bytes(state)
        await browser.upload_file(local=local_path, remote=f"{SESSION_ROOT}/{name}")


async def add_login(browser, profile: BrowserProfile) -> None:
    """Add the profile's login to a browser that runs. The browser does not restart,
    and its open pages and its other logins stay. With Read only on, the browser then
    drops each request to a domain of the login that is not a GET."""
    await _upload_state(browser, "add.json", [profile])
    command = [f"{SESSION_ROOT}/session-state", "add"]
    if profile.is_read_only:
        command.append(profile.site)
    added = await browser.exec(command, timeout=SESSION_LAUNCH_TIMEOUT_SECONDS)
    if added.returncode:
        raise BrowserLaunchError(profile.site, added.stderr.strip())


async def launch(
    browser,
    name: str | None,
    profiles: list[BrowserProfile],
    *,
    headless: bool,
    env: dict[str, str],
    proxy: str,
    is_sign_in: bool = False,
) -> None:
    """Start the launcher and wait for Chrome to report ready. The browser starts with
    the login of each profile of ``profiles``, which have one owner. The window of a
    sign-in starts with the whole state of the owner. ``env`` reaches the launcher's
    process; an empty value is left unset. An empty ``proxy`` leaves the browser on the
    box IP. ``name`` is what the error names the browser by: its site, or else its
    session."""
    # The scripts ship with this code, so a change to them needs no template build.
    for script in ("session-launch", "session-state"):
        await browser.upload_file(
            local=Path(__file__).with_name(script), remote=f"{SESSION_ROOT}/{script}", mode=0o755
        )
    if proxy:
        # The proxy URL can hold a password. In the environment, a page reads it at
        # file:///proc/self/environ. The launcher reads this file and deletes it.
        await browser.write_secret(remote=f"{SESSION_ROOT}/proxy", secret=proxy)
    command = f"{SESSION_ROOT}/session-launch {'--headless' if headless else '--headed'}"
    if is_sign_in:
        env = env | {"DRUKS_BROWSER_LOGIN": "1"}
    if profiles:
        await _upload_state(browser, "state.json", profiles, is_sign_in=is_sign_in)
    assignments = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items() if value)
    env_prefix = f"env {assignments} " if assignments else ""
    ready = await browser.exec(
        [
            "sh",
            "-c",
            f"nohup setsid {env_prefix}{command} "
            f">{SESSION_ROOT}/launch.log 2>&1 </dev/null & "
            'launcher=$!; attempt=0; while [ "$attempt" -lt 300 ]; do '
            f"if [ -f {SESSION_ROOT}/.runtime/ready.json ]; then exit 0; fi; "
            'if ! kill -0 "$launcher" 2>/dev/null; then '
            f"cat {SESSION_ROOT}/launch.log >&2; exit 1; fi; "
            "sleep 0.1; attempt=$((attempt + 1)); done; "
            "printf 'browser did not become ready\\n' >&2; exit 1",
        ],
        timeout=SESSION_LAUNCH_TIMEOUT_SECONDS,
    )
    if ready.returncode:
        raise BrowserLaunchError(name, ready.stderr.strip())


async def export_state(browser, site: str | None) -> bytes:
    """Read the storage state of the whole browser, which stays open. A profile keeps
    its part of it. ``site`` is what the error names the browser by. A browser that
    opens each site has none."""
    exported = await browser.exec(
        [f"{SESSION_ROOT}/session-state", "export"], timeout=SESSION_EXPORT_TIMEOUT_SECONDS
    )
    if exported.returncode:
        raise BrowserExportError(site, exported.stderr.strip())
    with tempfile.TemporaryDirectory(prefix="druks-browser-") as staging:
        exported_path = Path(staging) / "state.json"
        await browser.download(remote=f"{SESSION_ROOT}/out/state.json", local=exported_path)
        return exported_path.read_bytes()
