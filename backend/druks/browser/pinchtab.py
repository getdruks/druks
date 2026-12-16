from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx

from druks.browser.constants import PINCHTAB_PORT, PINCHTAB_REQUEST_TIMEOUT_SECONDS
from druks.browser.exceptions import BrowserCommandError

if TYPE_CHECKING:
    from druks.sandbox.host import Host


class PinchTab:
    """A borrowed browser, driven through the PinchTab bridge. Every method
    works in the tab of the last ``navigate``."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    @classmethod
    @asynccontextmanager
    async def connect(cls, browser: "Host", token: str):
        """The bridge in ``browser``'s container, reached over an SSH forward."""
        listener = await browser.forward_local_port(PINCHTAB_PORT)
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{listener.get_port()}",
                # PinchTab keeps the current tab of each caller that gives a name.
                headers={"Authorization": f"Bearer {token}", "X-Agent-Id": "druks"},
                timeout=PINCHTAB_REQUEST_TIMEOUT_SECONDS,
            ) as http:
                yield cls(http)
        finally:
            listener.close()

    async def navigate(self, url: str) -> dict:
        """Open a page in the current tab. A navigation hangs in a tab that crashed or
        closed, so a tab that does not answer gets a new one in its place."""
        page: dict = {"url": url}
        try:
            await self.evaluate("1")
        except BrowserCommandError:
            page["newTab"] = True
        response = await self._send("POST", "/navigate", json=page)
        return response.json()

    async def evaluate(self, expression: str):
        """The JSON value of ``expression`` in the page. A promise resolves first."""
        response = await self._send(
            "POST", "/evaluate", json={"expression": expression, "awaitPromise": True}
        )
        return response.json()["result"]

    async def snapshot(self) -> str:
        """The accessibility tree, one line for each element. Its refs name elements for
        ``action``."""
        # PinchTab's JSON format asks Chrome about each element in turn, 10 seconds on a
        # long page.
        response = await self._send("GET", "/snapshot", params={"format": "compact"})
        return response.text

    async def text(self) -> str:
        response = await self._send("GET", "/text")
        return response.json()["text"]

    async def action(self, kind: str, **fields) -> dict:
        """One PinchTab action, such as ``action("click", selector="#more")``."""
        response = await self._send("POST", "/action", json={"kind": kind, **fields})
        return response.json()

    async def _send(self, method: str, path: str, **request) -> httpx.Response:
        response = await self.http.request(method, path, **request)
        if response.is_success:
            return response
        raise BrowserCommandError(path.removeprefix("/"), response.json()["error"])
