"""The calls of web to an app server."""

import asyncio
import json
import logging
import socket
import time
from base64 import b64decode, b64encode
from collections.abc import Awaitable, Callable

import httpx

from druks.apps.exceptions import InvalidSettingsError
from druks.durable.exceptions import FatalError

from . import signature
from .exceptions import AppServerDownError, AppServerNotReachedError

logger = logging.getLogger(__name__)

# How long the app server can give no answer before the run fails.
GIVE_UP_SECONDS = 10 * 60
MAX_WAIT_SECONDS = 30
# A read of rows is short, so an app server that gives no answer in this time does not work.
READ_SECONDS = 30
# The dashboard waits for the counts of each app, and the Inbox for the rows of each one.
COUNT_SECONDS = 5
# A step can take hours, and an app server that goes away with no word closes no connection. The
# system then asks after a minute, and ends the connection after three asks with no reply.
KEEPALIVE = [
    (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    # macOS has its own name for the first one.
    (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPIDLE", None) or socket.TCP_KEEPALIVE, 60),
    (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10),
    (socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3),
]


class AppServerClient:
    """An app server at ``url`` that serves ``release``. ``secret`` signs each message."""

    def __init__(self, url: str, *, release: str, secret: bytes) -> None:
        self.url = url
        self.release = release
        self.secret = secret
        # How many requests go on, by the address of the app server that they went to.
        self.requests_in_flight: dict[str, int] = {}
        self._is_open = asyncio.Event()
        self._is_open.set()

    def switch_to(self, url: str, *, release: str, secret: bytes) -> None:
        """Send each later request to the app server at ``url``. Each class of web keeps this
        client, so a run that goes on calls the new app server at its next try."""
        self.url = url
        self.release = release
        self.secret = secret

    async def put_packages(
        self, source: bytes, wheels: dict[str, bytes], *, is_resolved: bool
    ) -> tuple[str, dict[str, bytes]]:
        """Let the app server build ``source`` and install its wheel with ``wheels``, before it gets
        its files. Return what ``wheels.install_wheels`` gives there."""
        call = {
            "source": b64encode(source).decode(),
            "wheels": {name: b64encode(wheel).decode() for name, wheel in wheels.items()},
            "is_resolved": is_resolved,
        }
        answer = await self._request("/_druks/packages", call, method="PUT", timeout=300)
        return answer["built"], {name: b64decode(wheel) for name, wheel in answer["wheels"].items()}

    async def put_files(self, files: dict[str, str], disabled_apps: list[str]) -> dict:
        """Give the app server its files, and the apps that druks.toml turns off. Return its
        manifest."""
        call = {"files": files, "disabled_apps": disabled_apps}
        return await self._request("/_druks/files", call, method="PUT", timeout=120)

    async def list_table_changes(self, core_revisions: dict[str, str]) -> dict:
        """What the tables of the apps of the app server need, as ``tables.list_changes`` and
        ``tables.list_migrations`` give it."""
        call = {"core_revisions": core_revisions}
        return await self._request("/_druks/tables", call, timeout=READ_SECONDS)

    def hold_requests(self) -> None:
        """Let each later request wait, while core changes a table in a way that the app server of
        before cannot live with."""
        self._is_open.clear()

    def release_requests(self) -> None:
        """Send the requests that wait, and each later one."""
        self._is_open.set()

    async def get_manifest(self) -> dict:
        """What the app server declares, as it answered to its files."""
        return await self._request("/_druks/manifest", None, method="GET", timeout=READ_SECONDS)

    async def get_health(self) -> dict:
        """The signed health of the app server: its release, the digest of its files, its apps."""
        return await self._request("/_druks/health", None, method="GET", timeout=10)

    async def take_step(
        self, run_id: str, call: dict, read_current: Callable[[], Awaitable[dict]]
    ) -> dict:
        """The answer of the app server to ``call``, a ``StepCall`` without the fields that
        ``read_current`` gives. This does not stop a call that goes on."""
        try:
            return await self._post_until_answered(
                f"/_druks/runs/{run_id}/step", call, read_current=read_current
            )
        except AppServerDownError as error:
            raise FatalError(
                f"The app server does not answer: {error}. Retry the run when the app server "
                "is up again."
            ) from error

    async def list_timer_starts(self, kind: str, timer: dict) -> list[dict]:
        """What ``timer``, a ``Timer`` of the workflow ``kind``, starts."""
        return (await self._ask_starts(kind, timer))["starts"]

    async def read_tick_rows(self, kind: str) -> dict:
        """What a tick of the workflow ``kind`` finds in the rows, as
        ``manifests.steps.read_tick_rows`` gives it."""
        return await self._ask_starts(kind, None)

    async def _ask_starts(self, kind: str, timer: dict | None) -> dict:
        request = {"kind": kind, "timer": timer}
        return await self._post_until_answered("/_druks/starts", request, timeout=READ_SECONDS)

    async def list_changed_fields(self, kind: str, approval: dict) -> dict[str, str]:
        """What ``list_changed_fields`` of the workflow ``kind`` gives for ``approval``. This
        calls one time, because a person waits for the answer."""
        request = {"kind": kind, **approval}
        answer = await self._request("/_druks/approvals", request, timeout=READ_SECONDS)
        return answer["changed_fields"]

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
        """The answer of the app server to one question about the settings of ``app``, as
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
        answer = await self._request("/_druks/settings", request, timeout=READ_SECONDS)
        if refused_fields := answer.get("refused_fields"):
            raise InvalidSettingsError(request.get("app") or request["kind"], refused_fields)
        if refusal := answer.get("refusal"):
            raise ValueError(refusal)
        return answer["answer"]

    async def poll(self, watcher: str, position: object, answers: list[dict]) -> dict:
        """The next call of the client that the ``poll`` of the file ``watcher`` makes after
        ``answers``, or its end. The poll has a limit of its own."""
        request = {"release": self.release, "position": position, "answers": answers}
        return await self._request(f"/_druks/watchers/{watcher}/poll", request)

    async def list_held_timers(self, app: str) -> dict[str, list[dict]]:
        """The timers of the rows of ``app`` that hold a time ahead, by workflow. This calls
        one time, because the start of web waits for it."""
        request = {"release": self.release, "app": app}
        return (await self._request("/_druks/timers", request, timeout=READ_SECONDS))["timers"]

    async def _post_until_answered(
        self,
        path: str,
        call: dict,
        *,
        read_current: Callable[[], Awaitable[dict]] | None = None,
        timeout: float | None = None,
    ) -> dict:
        """The answer of the app server to ``call``. While the app server does not answer, this
        calls again, each time with the fields that ``read_current`` gives then. It gives up
        when a call fails ``GIVE_UP_SECONDS`` after the first one that failed. The time starts
        again after a call that went on for as long as that, because the app server was up."""
        first_failure = None
        wait = 1
        while True:
            if read_current:
                call = call | await read_current()
            started = time.monotonic()
            try:
                return await self._request(path, call, timeout=timeout)
            except AppServerDownError as error:
                logger.warning("The app server did not answer %s. %s", path, error)
                now = time.monotonic()
                if not first_failure or now - started >= GIVE_UP_SECONDS:
                    first_failure = now
                    wait = 1
                if now - first_failure >= GIVE_UP_SECONDS:
                    raise
            await asyncio.sleep(wait)
            wait = min(wait * 2, MAX_WAIT_SECONDS)

    async def send_request(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``RouteRequest``. This calls one time: the
        route can have saved its writes also when no answer comes."""
        return await self._request("/_druks/requests", request)

    async def ask_webhook(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``WebhookRequest``. This calls one time,
        because the sender of a delivery sends it again."""
        return await self._request("/_druks/webhooks", request)

    async def send_event(self, request: dict) -> dict:
        """The answer of the app server to ``request``, an ``EventRequest``. This calls one time."""
        return await self._request("/_druks/events", request)

    async def read_page(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``RouteRequest`` for a page."""
        return await self._request("/_druks/pages", request, timeout=READ_SECONDS)

    async def list_summaries(self, request: dict) -> list[dict]:
        """The subjects that ``request``, a ``SummariesRequest``, asks for."""
        answer = await self._request("/_druks/summaries", request, timeout=READ_SECONDS)
        return answer["summaries"]

    async def count_pages(self, request: dict) -> dict[str, int]:
        """The number beside each page, for ``request``, a ``CountsRequest``."""
        return (await self._request("/_druks/counts", request, timeout=COUNT_SECONDS))["counts"]

    async def read_rows(self, request: dict) -> list[dict]:
        """What an item of the Inbox shows of each row of ``request``, a ``RowsRequest``."""
        return (await self._request("/_druks/rows", request, timeout=COUNT_SECONDS))["rows"]

    async def _request(
        self, path: str, call: dict | None, *, timeout: float | None = None, method: str = "POST"
    ) -> dict:
        """The answer of the app server to ``call``. The whole call can take ``timeout``
        seconds. With none, a step and a route take as long as they need."""
        await self._is_open.wait()
        url, secret = self.url, self.secret
        if call and "release" in call:
            # The app server can be another one after the wait.
            call = call | {"release": self.release}
        body = json.dumps(call).encode() if call else b""
        headers = {
            "Content-Type": "application/json",
            signature.PROTOCOL_HEADER: signature.PROTOCOL,
            signature.SIGNATURE_HEADER: signature.sign(secret, method, path, body),
        }
        self.requests_in_flight[url] = self.requests_in_flight.get(url, 0) + 1
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(None, connect=5),
                    transport=httpx.AsyncHTTPTransport(socket_options=KEEPALIVE),
                ) as http,
            ):
                response = await http.request(method, f"{url}{path}", content=body, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise AppServerNotReachedError(f"{type(error).__name__} {error}".strip()) from error
        except TimeoutError as error:
            raise AppServerDownError(f"no answer in {timeout} seconds") from error
        except httpx.TransportError as error:
            raise AppServerDownError(f"{type(error).__name__} {error}".strip()) from error
        finally:
            self.requests_in_flight[url] -= 1
        signed = response.headers.get(signature.SIGNATURE_HEADER, "")
        if not signature.is_signed(signed, secret, method, path, response.content):
            # A proxy before the app server answers a 5xx, and the app server a 401.
            if response.status_code >= 500:
                raise AppServerDownError(f"HTTP {response.status_code}")
            raise FatalError(
                f"The answer of the app server has no right signature: HTTP {response.status_code} "
                f"{response.text}. Make sure that Druks and the app server have the same "
                "DRUKS_APP_SERVER_SECRET, the same version of Druks and the same time."
            )
        if response.status_code == 200:
            return response.json()
        if response.status_code == 500:
            raise AppServerDownError("the app server had an error, which its log shows")
        refusal = response.json()
        if refusal.get("code") == "no_files":
            raise AppServerNotReachedError(refusal["detail"])
        if refusal.get("code") == "replaced":
            raise AppServerDownError(refusal["detail"])
        raise FatalError(f"The app server refused the call: {refusal['detail']}")
