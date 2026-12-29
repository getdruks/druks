"""The calls of web to an apps box."""

import asyncio
import json
import logging
import socket
import time
from collections.abc import Awaitable, Callable

import httpx

from druks.apps.exceptions import InvalidSettingsError
from druks.durable.exceptions import FatalError

from . import signature
from .exceptions import BoxDownError, BoxNotReachedError

logger = logging.getLogger(__name__)

# How long the box can give no answer before the run fails.
GIVE_UP_SECONDS = 10 * 60
MAX_WAIT_SECONDS = 30
# A read of rows is short, so a box that gives no answer in this time does not work.
READ_SECONDS = 30
# The dashboard of all apps waits for the counts of each one.
COUNT_SECONDS = 5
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

    async def take_step(
        self, run_id: str, call: dict, read_current: Callable[[], Awaitable[dict]]
    ) -> dict:
        """The answer of the box to ``call``, a ``StepCall`` without the fields that
        ``read_current`` gives. This does not stop a call that goes on."""
        try:
            return await self._post_until_answered(
                f"/_druks/runs/{run_id}/step", call, read_current=read_current
            )
        except BoxDownError as error:
            raise FatalError(
                f"The apps box does not answer: {error}. Retry the run when the box is up again."
            ) from error

    async def list_timer_starts(self, kind: str, timer: dict) -> list[dict]:
        """What ``timer``, a ``Timer`` of the workflow ``kind``, starts."""
        return (await self._ask_starts(kind, timer))["starts"]

    async def read_tick_rows(self, kind: str) -> dict:
        """What a tick of the workflow ``kind`` finds in the rows, as
        ``manifests.steps.read_tick_rows`` gives it."""
        return await self._ask_starts(kind, None)

    async def _ask_starts(self, kind: str, timer: dict | None) -> dict:
        request = {"release": self.release, "kind": kind, "timer": timer}
        return await self._post_until_answered("/_druks/starts", request, timeout=READ_SECONDS)

    async def check_setting(self, kind: str, overrides: dict, field: str, value: object) -> object:
        """What ``Workflow._check_setting`` of the workflow ``kind`` gives. This calls one time,
        because a person waits for the answer."""
        request = {
            "release": self.release,
            "kind": kind,
            "overrides": overrides,
            "asks": "value",
            "field": field,
            "value": value,
        }
        return await self._ask_settings(request)

    async def ask_app_settings(
        self, app: str, overrides: dict, asks: str, **question: object
    ) -> object:
        """The answer of the box to one question about the settings of ``app``, as
        ``SettingsRequest`` says. This calls one time, because a person waits for the answer."""
        request = {
            "release": self.release,
            "app": app,
            "overrides": overrides,
            "asks": asks,
            **question,
        }
        return await self._ask_settings(request)

    async def _ask_settings(self, request: dict) -> object:
        answer = await self._post("/_druks/settings", request, timeout=READ_SECONDS)
        if refused_fields := answer.get("refused_fields"):
            raise InvalidSettingsError(request.get("app") or request["kind"], refused_fields)
        if refusal := answer.get("refusal"):
            raise ValueError(refusal)
        return answer["answer"]

    async def poll(self, watcher: str, position: object, answers: list[dict]) -> dict:
        """The next call of the client that the ``poll`` of the file ``watcher`` makes after
        ``answers``, or its end. The poll has a limit of its own."""
        request = {"release": self.release, "position": position, "answers": answers}
        return await self._post(f"/_druks/watchers/{watcher}/poll", request)

    async def list_held_timers(self, app: str) -> dict[str, list[dict]]:
        """The timers of the rows of ``app`` that hold a time ahead, by workflow. This calls
        one time, because the start of web waits for it."""
        request = {"release": self.release, "app": app}
        return (await self._post("/_druks/timers", request, timeout=READ_SECONDS))["timers"]

    async def _post_until_answered(
        self,
        path: str,
        call: dict,
        *,
        read_current: Callable[[], Awaitable[dict]] | None = None,
        timeout: float | None = None,
    ) -> dict:
        """The answer of the box to ``call``. While the box does not answer, this calls again,
        each time with the fields that ``read_current`` gives then.
        It gives up when a call fails ``GIVE_UP_SECONDS`` after the first one that failed. The
        time starts again after a call that went on for as long as that, because the box was
        up."""
        first_failure = None
        wait = 1
        while True:
            if read_current:
                call = call | await read_current()
            started = time.monotonic()
            try:
                return await self._post(path, call, timeout=timeout)
            except BoxDownError as error:
                logger.warning("The apps box did not answer %s. %s", path, error)
                now = time.monotonic()
                if not first_failure or now - started >= GIVE_UP_SECONDS:
                    first_failure = now
                    wait = 1
                if now - first_failure >= GIVE_UP_SECONDS:
                    raise
            await asyncio.sleep(wait)
            wait = min(wait * 2, MAX_WAIT_SECONDS)

    async def send_request(self, request: dict) -> dict:
        """The answer of the box to ``request``, a ``RouteRequest``. This calls one time: the
        route can have saved its writes also when no answer comes."""
        return await self._post("/_druks/requests", request)

    async def ask_webhook(self, request: dict) -> dict:
        """The answer of the box to ``request``, a ``WebhookRequest``. This calls one time,
        because the sender of a delivery sends it again."""
        return await self._post("/_druks/webhooks", request)

    async def send_event(self, request: dict) -> dict:
        """The answer of the box to ``request``, an ``EventRequest``. This calls one time."""
        return await self._post("/_druks/events", request)

    async def read_page(self, request: dict) -> dict:
        """The answer of the box to ``request``, a ``RouteRequest`` for a page."""
        return await self._post("/_druks/pages", request, timeout=READ_SECONDS)

    async def list_summaries(self, request: dict) -> list[dict]:
        """The subjects that ``request``, a ``SummariesRequest``, asks for."""
        answer = await self._post("/_druks/summaries", request, timeout=READ_SECONDS)
        return answer["summaries"]

    async def count_pages(self, request: dict) -> dict[str, int]:
        """The number beside each page, for ``request``, a ``CountsRequest``."""
        return (await self._post("/_druks/counts", request, timeout=COUNT_SECONDS))["counts"]

    async def _post(self, path: str, call: dict, *, timeout: float | None = None) -> dict:
        """The answer of the box to ``call``. The whole call can take ``timeout`` seconds. With
        none, a step and a route take as long as they need."""
        body = json.dumps(call).encode()
        headers = {
            "Content-Type": "application/json",
            signature.PROTOCOL_HEADER: signature.PROTOCOL,
            signature.SIGNATURE_HEADER: signature.sign(self.secret, "POST", path, body),
        }
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(None, connect=5),
                    transport=httpx.AsyncHTTPTransport(socket_options=KEEPALIVE),
                ) as http,
            ):
                response = await http.post(f"{self.url}{path}", content=body, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise BoxNotReachedError(f"{type(error).__name__} {error}".strip()) from error
        except TimeoutError as error:
            raise BoxDownError(f"no answer in {timeout} seconds") from error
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
        if refusal.get("code") == "no_files":
            raise BoxNotReachedError(refusal["detail"])
        if refusal.get("code") == "replaced":
            raise BoxDownError(refusal["detail"])
        raise FatalError(f"The apps box refused the call: {refusal['detail']}")
