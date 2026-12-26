import asyncio
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import asyncssh
from fastapi import WebSocket

from druks.browser import exceptions
from druks.browser.constants import (
    LOGIN_WINDOW_KEY_PREFIX,
    LOGIN_WINDOW_LEASE_SECONDS,
    LOGIN_WINDOW_TTL_SECONDS,
    SCREEN_CHUNK_BYTES,
    VNC_PORT,
)
from druks.browser.models import BrowserProfile
from druks.browser.sessions import export_state, open_browser
from druks.exceptions import DruksError
from druks.redis import get_client
from druks.sandbox.client import sandbox_client
from druks.settings import get_settings


class LoginWindow:
    """The browser that a person signs into by hand for a profile: their own, or a
    shared one for an admin. The person opens it, watches it over a WebSocket, then
    saves or cancels. Each is a separate request, so Redis keeps a record of the
    window between them, and its container runs on the Druks box. When the person
    walks away, the record lapses: ``seconds_left`` is the time until then."""

    def __init__(
        self, profile_id: str, host_id: str, seconds_left: int = LOGIN_WINDOW_TTL_SECONDS
    ) -> None:
        self.profile_id = profile_id
        self.host_id = host_id
        self.seconds_left = seconds_left

    @classmethod
    async def open(cls, profile: BrowserProfile) -> "LoginWindow":
        await cls.close_for(profile.id)
        settings = get_settings()
        # Every proxy scope covers the login window, so it always gets the proxy and TZ.
        host_id = await open_browser(
            profile.site,
            [profile],
            env={
                "TZ": settings.browser.timezone,
                "DRUKS_BROWSER_URL": f"https://{profile.site}",
            },
            proxy=settings.browser.proxy.get_secret_value(),
            lease_seconds=LOGIN_WINDOW_LEASE_SECONDS,
            is_sign_in=True,
        )
        # The first lease started before the browser did, and a slow start uses up its last minute.
        expires_at = datetime.now(UTC) + timedelta(seconds=LOGIN_WINDOW_LEASE_SECONDS)
        await sandbox_client.set_expiry(host_id=host_id, expires_at=expires_at)
        await get_client().set(
            _key(profile.id), json.dumps({"host_id": host_id}), ex=LOGIN_WINDOW_TTL_SECONDS
        )
        return cls(profile.id, host_id)

    @classmethod
    async def get_for_profile(cls, profile_id: str) -> "LoginWindow":
        """The window that is open for this profile; raises once it is
        saved, cancelled, or aged out, which is every caller's cue to stop."""
        record = await get_client().get(_key(profile_id))
        if record:
            seconds_left = max(await get_client().ttl(_key(profile_id)), 0)
            return cls(profile_id, json.loads(record)["host_id"], seconds_left)
        raise exceptions.BrowserLoginWindowGoneError

    @classmethod
    async def close_for(cls, profile_id: str) -> None:
        """Close the profile's open window, if it has one."""
        if record := await get_client().get(_key(profile_id)):
            await cls(profile_id, json.loads(record)["host_id"])._close()

    async def save(self, profile: BrowserProfile) -> None:
        """Store what the person logged into as the login of the profile, then tear
        the window down. The window holds the whole state of the owner. The profile
        keeps the part of its site, and the owner keeps the state of each domain that
        none of their profiles serves, so a sign-in that goes through a sign-in service
        finds that service signed in at the next sign-in."""
        try:
            async with sandbox_client.attach(host_id=self.host_id) as browser:
                storage_state = await export_state(browser, profile.site)
            await profile.save_login(storage_state)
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
    # Behind a TLS edge Druks sees ws while the Origin of the browser says https, so
    # only the host compares, and the host is the boundary that matters.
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


async def stream_screen(websocket: WebSocket, host_id: str) -> None:
    """Put the person's canvas in front of the box's screen until either hangs up. The
    VNC port listens on loopback behind an authenticated SSH channel, so the two ends
    speak RFB to each other and nothing here reads a byte of it."""
    try:
        async with sandbox_client.attach(host_id=host_id) as browser:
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
    except (OSError, asyncssh.Error, DruksError):
        await websocket.close(code=1011)
