from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import BrowserbaseError

# The fields of a session that drive its browser. Druks records what a step returns, and a step
# can return a session, so the client keeps these fields out of each session that it returns.
CONNECT_FIELDS = ("connectUrl", "seleniumRemoteUrl", "signingKey")
# The statuses of a session that ended. Browserbase never changes such a status.
FINAL_STATUSES = ("COMPLETED", "TIMED_OUT", "ERROR")


def session_details(session: dict) -> dict:
    return {name: value for name, value in session.items() if name not in CONNECT_FIELDS}


class BrowserbaseClient(ServiceClient):
    """Browserbase's API, as the API key of one project. Each call sends Browserbase's JSON as
    it is, and returns Browserbase's answer. A session that the client returns holds no
    connect URL: ``get_connect_url`` gives the URL where Playwright connects."""

    name = "Browserbase"
    error = BrowserbaseError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/v1"
        self.headers = {"x-bb-api-key": api_key}

    @asynccontextmanager
    async def session(self, options: dict | None = None, *, timeout: int) -> AsyncIterator[dict]:
        """Start a session and request its release on exit, including cancellation."""
        session = await self.create_session(options, timeout=timeout)
        try:
            yield session
        except BaseException:
            with suppress(BrowserbaseError, httpx.HTTPError, ValueError):
                await self.release_session(session["id"])
            raise
        else:
            await self.release_session(session["id"])

    async def create_session(self, options: dict | None = None, *, timeout: int) -> dict:
        """Start a browser session that ends after ``timeout`` seconds, from 60 to 21,600, and
        return it: ``POST /v1/sessions``. ``options`` are the other fields of Browserbase's
        request, such as ``browserSettings``, whose ``context`` names the context of the
        session. The call always sends ``timeout``, so a session that nobody releases ends at
        a time that its caller chose, not at the default of the project. A create that runs
        again starts a second session."""
        session = await self.request(
            "POST", "/sessions", json={**(options or {}), "timeout": timeout}
        )
        return session_details(session)

    async def get_session(self, session_id: str) -> dict:
        """The session ``session_id``, with its ``status``: ``GET /v1/sessions/{session_id}``."""
        session = await self.request("GET", f"/sessions/{quote(session_id, safe='')}")
        return session_details(session)

    async def get_connect_url(self, session_id: str) -> str:
        """The URL that Playwright connects to the browser of the session ``session_id`` with,
        in ``connect_over_cdp``: the ``connectUrl`` of ``GET /v1/sessions/{session_id}``. The
        URL drives the browser until the session ends, so a step uses it and does not return
        it. A session that ended raises BrowserbaseError."""
        session = await self.request("GET", f"/sessions/{quote(session_id, safe='')}")
        if session["status"] in FINAL_STATUSES:
            raise BrowserbaseError(
                f"The Browserbase session {session_id} ended with the status "
                f"{session['status']}. Create a new session."
            )
        return session["connectUrl"]

    async def release_session(self, session_id: str) -> dict:
        """Ask Browserbase to end the session ``session_id`` before its timeout, and return the
        session: ``POST /v1/sessions/{session_id}`` with the status ``REQUEST_RELEASE``.
        Browserbase charges for a session until it ends. A session with ``keepAlive`` runs
        until its timeout unless an app releases it."""
        session = await self.request(
            "POST", f"/sessions/{quote(session_id, safe='')}", json={"status": "REQUEST_RELEASE"}
        )
        return session_details(session)

    async def create_context(self, body: dict | None = None) -> dict:
        """Make a context, which keeps the cookies, the local storage and the logins of a
        browser from one session to the next, and return it with its ``id``:
        ``POST /v1/contexts``. ``body`` holds Browserbase's fields, such as a ``name``. A
        create that runs again makes a second context, unless ``body`` names it: Browserbase
        keeps the name of each context unique in the project."""
        return await self.request("POST", "/contexts", json=body or {})
