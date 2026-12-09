import asyncio
import json
from urllib.parse import urlsplit

import asyncssh
from fastapi import WebSocket

from druks.browser import exceptions
from druks.browser.constants import (
    LOGIN_WINDOW_KEY_PREFIX,
    LOGIN_WINDOW_TTL_SECONDS,
    SCREEN_CHUNK_BYTES,
    VNC_PORT,
)
from druks.browser.enums import BrowserSessionPayloadFormat
from druks.browser.models import StoredBrowserSession
from druks.browser.sessions import BrowserSession, export_state, launch, seed_state
from druks.redis import get_client
from druks.sandbox.client import sandbox_client
from druks.sandbox.templates import get_template_id
from druks.settings import get_settings


class LoginWindow:
    """The browser that the owner of a profile signs into by hand. The owner
    opens it, watches it over a WebSocket, then saves or cancels — each a
    separate request, so it lives in Redis (and its container on the Druks
    box) between them, and frees itself on the record's TTL if the owner
    walks away."""

    def __init__(self, profile_id: str, host_id: str) -> None:
        self.profile_id = profile_id
        self.host_id = host_id

    @classmethod
    async def open(cls, profile: StoredBrowserSession) -> "LoginWindow":
        await cls.close_for(profile.id)
        settings = get_settings()
        try:
            # A web request is not a run, so it does not wait for a template build.
            template = await get_template_id(BrowserSession.sandbox, wait=False)
            browser = await sandbox_client.provision(
                provider=BrowserSession.sandbox.provider, template=template
            )
        except Exception as error:
            raise exceptions.BrowserLaunchError(profile.site, str(error)) from error
        try:
            await seed_state(browser, profile)
            # Every proxy scope covers the login window, so it always gets the
            # proxy and TZ.
            await launch(
                browser,
                profile.site,
                headless=False,
                env={
                    "TZ": settings.browser.timezone,
                    "DRUKS_BROWSER_PROXY": settings.browser.proxy.get_secret_value(),
                    "DRUKS_BROWSER_URL": f"https://{profile.site}",
                },
            )
        except BaseException:
            await sandbox_client.release(host_id=browser.id)
            raise
        finally:
            await browser.aclose()
        await get_client().set(
            _key(profile.id),
            json.dumps({"host_id": browser.id}),
            ex=LOGIN_WINDOW_TTL_SECONDS,
        )
        return cls(profile.id, browser.id)

    @classmethod
    async def get_for_profile(cls, profile_id: str) -> "LoginWindow":
        """The window the owner has open for this profile; raises once it is
        saved, cancelled, or aged out, which is every caller's cue to stop."""
        record = await get_client().get(_key(profile_id))
        if record:
            return cls(profile_id, json.loads(record)["host_id"])
        raise exceptions.BrowserLoginWindowGoneError

    @classmethod
    async def close_for(cls, profile_id: str) -> None:
        """Close the profile's open window, if it has one."""
        if record := await get_client().get(_key(profile_id)):
            await cls(profile_id, json.loads(record)["host_id"])._close()

    async def stream(self, websocket: WebSocket) -> None:
        """Put the operator's canvas in front of the container's screen until
        either hangs up. The VNC port listens on loopback behind an
        authenticated SSH channel, so the two ends speak RFB to each other and
        nothing here reads a byte of it."""
        async with sandbox_client.attach(host_id=self.host_id) as browser:
            screen_reader, screen_writer = await browser.open_tcp_connection("127.0.0.1", VNC_PORT)
            await websocket.accept()
            directions = (
                asyncio.create_task(_carry_clicks(websocket, screen_writer)),
                asyncio.create_task(_carry_screen(websocket, screen_reader)),
            )
            try:
                await asyncio.wait(directions, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Whichever end hung up, the other has nobody left to talk to.
                for direction in directions:
                    direction.cancel()
                await asyncio.gather(*directions, return_exceptions=True)
                screen_writer.close()

    async def save(self, profile: StoredBrowserSession) -> None:
        """Store what the owner logged into as the profile's payload, then tear
        the window down. A login always captures a profile directory, so a
        profile imported as storage_state becomes one here."""
        try:
            async with sandbox_client.attach(host_id=self.host_id) as browser:
                payload = await export_state(browser, profile.site)
            await profile.store_payload(
                payload, payload_format=BrowserSessionPayloadFormat.PROFILE_DIR
            )
        finally:
            await self._close()

    async def cancel(self) -> None:
        await self._close()

    async def _close(self) -> None:
        await sandbox_client.release(host_id=self.host_id)
        await get_client().delete(_key(self.profile_id))


def _key(profile_id: str) -> str:
    return f"{LOGIN_WINDOW_KEY_PREFIX}{profile_id}"


def is_same_origin(websocket: WebSocket) -> bool:
    # The browser reaches Druks at urls.endpoint. An edge can rewrite Host to its
    # upstream address, so Host is the fallback only when no endpoint is set.
    # A TLS edge leaves us seeing ws while the browser's Origin says https, so
    # only the host is comparable — and it's the boundary that matters.
    endpoint = get_settings().urls.endpoint
    origins = websocket.headers.getlist("origin")
    hosts = [urlsplit(endpoint).netloc] if endpoint else websocket.headers.getlist("host")
    return (
        len(origins) == 1
        and len(hosts) == 1
        and urlsplit(origins[0]).netloc.lower() == hosts[0].lower()
    )


async def _carry_clicks(websocket: WebSocket, screen_writer: asyncssh.SSHWriter[bytes]) -> None:
    while (message := await websocket.receive())["type"] != "websocket.disconnect":
        if clicks := message.get("bytes"):
            screen_writer.write(clicks)
            await screen_writer.drain()


async def _carry_screen(websocket: WebSocket, screen_reader: asyncssh.SSHReader[bytes]) -> None:
    while pixels := await screen_reader.read(SCREEN_CHUNK_BYTES):
        await websocket.send_bytes(pixels)
