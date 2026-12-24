"""The calls of web to an apps box."""

import asyncio
import json
import logging
import socket
import time

import httpx

from druks.durable.exceptions import FatalError

from . import signature
from .exceptions import BoxDownError

logger = logging.getLogger(__name__)

# How long the box can give no answer before the run fails.
GIVE_UP_SECONDS = 10 * 60
MAX_WAIT_SECONDS = 30
# A step can take hours, and a box that goes away with no word closes no connection. The
# system then asks after a minute, and ends the connection after three asks with no reply.
KEEPALIVE = [
    (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    # macOS has its own name for the first one.
    (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPIDLE", None) or socket.TCP_KEEPALIVE, 60),
    (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10),
    (socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3),
]


class BoxClient:
    """An apps box at ``url`` that serves ``release``. ``secret`` signs each message."""

    def __init__(self, url: str, *, release: str, secret: bytes) -> None:
        self.url = url
        self.release = release
        self.secret = secret

    async def take_step(self, run_id: str, call: dict) -> dict:
        """The answer of the box to ``call``, a ``StepCall``. While the box does not answer,
        this calls again. It gives up when a call fails ``GIVE_UP_SECONDS`` after the first
        one that failed. The time starts again after a call that went on for as long as that,
        because the box was up. This does not stop a call that goes on."""
        first_failure = None
        wait = 1
        while True:
            started = time.monotonic()
            try:
                return await self._post_step(run_id, call)
            except BoxDownError as error:
                logger.warning("Run %s: the apps box did not answer. %s", run_id, error)
                now = time.monotonic()
                if not first_failure or now - started >= GIVE_UP_SECONDS:
                    first_failure = now
                    wait = 1
                if now - first_failure >= GIVE_UP_SECONDS:
                    raise FatalError(
                        f"The apps box does not answer: {error}. Retry the run when the box is "
                        "up again."
                    ) from error
            await asyncio.sleep(wait)
            wait = min(wait * 2, MAX_WAIT_SECONDS)

    async def _post_step(self, run_id: str, call: dict) -> dict:
        path = f"/_druks/runs/{run_id}/step"
        body = json.dumps(call).encode()
        headers = {
            "Content-Type": "application/json",
            signature.PROTOCOL_HEADER: signature.PROTOCOL,
            signature.SIGNATURE_HEADER: signature.sign(self.secret, "POST", path, body),
        }
        try:
            # A step has no time limit.
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(None, connect=5),
                transport=httpx.AsyncHTTPTransport(socket_options=KEEPALIVE),
            ) as http:
                response = await http.post(f"{self.url}{path}", content=body, headers=headers)
        except httpx.TransportError as error:
            raise BoxDownError(f"{type(error).__name__} {error}".strip()) from error
        signed = response.headers.get(signature.SIGNATURE_HEADER, "")
        if not signature.is_signed(signed, self.secret, "POST", path, response.content):
            # A proxy before the box answers a 5xx, and the box a 401.
            if response.status_code >= 500:
                raise BoxDownError(f"HTTP {response.status_code}")
            raise FatalError(
                f"The answer of the apps box has no right signature: HTTP {response.status_code} "
                f"{response.text}. Make sure that Druks and the box have the same "
                "DRUKS_APPS_BOX_SECRET, the same version of Druks and the same time."
            )
        if response.status_code == 200:
            return response.json()
        if response.status_code == 500:
            raise BoxDownError("the box had an error, which its log shows")
        refusal = response.json()
        if refusal.get("code") in ("no_files", "replaced"):
            raise BoxDownError(refusal["detail"])
        raise FatalError(f"The apps box refused the call: {refusal['detail']}")
