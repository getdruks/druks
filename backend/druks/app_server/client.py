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


def _get_signature_headers(secret: bytes, method: str, path: str, body: bytes) -> dict[str, str]:
    return {
        signature.PROTOCOL_HEADER: signature.PROTOCOL,
        signature.SIGNATURE_HEADER: signature.sign(secret, method, path, body),
    }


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
        request = {
            "source": b64encode(source).decode(),
            "wheels": {name: b64encode(wheel).decode() for name, wheel in wheels.items()},
            "is_resolved": is_resolved,
        }
        answer = await self._send("/_druks/packages", request, method="PUT", timeout=300)
        return answer["built"], {name: b64decode(wheel) for name, wheel in answer["wheels"].items()}

    async def put_files(self, file_texts: dict[str, str], disabled_apps: list[str]) -> dict:
        """Give the app server ``file_texts``, the text of each file by its name, and
        the apps that druks.toml turns off. Return its manifest."""
        request = {"files": file_texts, "disabled_apps": disabled_apps}
        return await self._send("/_druks/files", request, method="PUT", timeout=120)

    async def list_table_changes(self, core_revisions: dict[str, str]) -> dict:
        """What the tables of the apps of the app server need, as
        ``table_sql.list_app_file_changes`` and ``table_sql.list_python_app_migrations`` give it."""
        request = {"core_revisions": core_revisions}
        return await self._send("/_druks/tables", request, timeout=READ_SECONDS)

    def hold_requests(self) -> None:
        """Let each later request wait, while core changes a table in a way that the app server of
        before cannot live with."""
        self._is_open.clear()

    def resume_requests(self) -> None:
        """Send the requests that wait, and each later one."""
        self._is_open.set()

    async def get_manifest(self) -> dict:
        """What the app server declares, as it answered to its files."""
        return await self._send("/_druks/manifest", None, method="GET", timeout=READ_SECONDS)

    def read_manifest_at_start(self) -> dict:
        """What ``get_manifest`` gives, for the start of web, which cannot await. Each answer that
        is not the signed manifest raises ``AppServerDownError``: web then starts without the
        app server."""
        path = "/_druks/manifest"
        headers = _get_signature_headers(self.secret, "GET", path, b"")
        try:
            answer = httpx.get(f"{self.url}{path}", headers=headers, timeout=3)
        except httpx.TransportError as error:
            raise AppServerDownError(f"{type(error).__name__} {error}".strip()) from error
        signed = answer.headers.get(signature.SIGNATURE_HEADER, "")
        if answer.status_code == 200 and signature.is_valid_signature(
            signed, self.secret, "GET", path, answer.content
        ):
            return answer.json()
        raise AppServerDownError(f"HTTP {answer.status_code} with no signature of the app server")

    async def get_health(self) -> dict:
        """The signed health of the app server: its release, the digest of its files, its apps."""
        return await self._send("/_druks/health", None, method="GET", timeout=10)

    async def send_step_request(
        self, run_id: str, request: dict, read_current_fields: Callable[[], Awaitable[dict]]
    ) -> dict:
        """The answer of the app server to ``request``, a ``StepRequest`` without the fields that
        ``read_current_fields`` gives. This does not stop a call that goes on."""
        try:
            return await self._send_until_answered(
                f"/_druks/runs/{run_id}/step", request, read_current_fields=read_current_fields
            )
        except AppServerDownError as error:
            raise FatalError(
                f"The app server does not answer: {error}. Retry the run when the app server "
                "is up again."
            ) from error

    async def list_timer_starts(self, kind: str, timer: dict) -> list[dict]:
        """What ``timer``, a ``Timer`` of the workflow ``kind``, starts."""
        return (await self._send_starts_request(kind, timer))["starts"]

    async def read_tick_rows(self, kind: str) -> dict:
        """What a tick of the workflow ``kind`` finds in the rows, as
        ``manifests.steps.read_tick_rows`` gives it."""
        return await self._send_starts_request(kind, None)

    async def _send_starts_request(self, kind: str, timer: dict | None) -> dict:
        request = {"kind": kind, "timer": timer}
        return await self._send_until_answered("/_druks/starts", request, timeout=READ_SECONDS)

    async def list_changed_fields(self, kind: str, approval: dict) -> dict[str, str]:
        """What ``list_changed_fields`` of the workflow ``kind`` gives for ``approval``. This
        calls one time, because a person waits for the answer."""
        request = {"kind": kind, **approval}
        answer = await self._send("/_druks/approvals", request, timeout=READ_SECONDS)
        return answer["changed_fields"]

    async def check_workflow_setting(
        self, kind: str, overrides: dict, field: str, value: object
    ) -> object:
        """What ``Workflow._check_setting`` of the workflow ``kind`` gives. This calls one time,
        because a person waits for the answer."""
        request = {
            "kind": kind,
            "overrides": overrides,
            "asks": "value",
            "field": field,
            "value": value,
        }
        return await self._send_settings_request(request)

    async def ask_app_settings(
        self, app_name: str, overrides: dict, question: str, **details: object
    ) -> object:
        """The answer of the app server to ``question`` about the settings of ``app_name``, with
        the ``details`` that ``SettingsRequest`` names. This calls one time,
        because a person waits for the answer."""
        request = {
            "app": app_name,
            "overrides": overrides,
            "asks": question,
            **details,
        }
        return await self._send_settings_request(request)

    async def _send_settings_request(self, request: dict) -> object:
        answer = await self._send(
            "/_druks/settings", request, timeout=READ_SECONDS, names_release=True
        )
        if refused_fields := answer.get("refused_fields"):
            raise InvalidSettingsError(request.get("app") or request["kind"], refused_fields)
        if refusal := answer.get("refusal"):
            raise ValueError(refusal)
        return answer["answer"]

    async def send_poll_request(
        self, watcher_name: str, position: object, answers: list[dict]
    ) -> dict:
        """The next call of the client that the ``poll`` of the file ``watcher_name`` makes after
        ``answers``, or its end. The poll has a limit of its own."""
        request = {"position": position, "answers": answers}
        return await self._send(
            f"/_druks/watchers/{watcher_name}/poll", request, names_release=True
        )

    async def list_held_timers(self, app_name: str) -> dict[str, list[dict]]:
        """The timers of the rows of ``app_name`` that hold a time ahead, by workflow. This calls
        one time, because the start of web waits for it."""
        answer = await self._send(
            "/_druks/timers", {"app": app_name}, timeout=READ_SECONDS, names_release=True
        )
        return answer["timers"]

    async def _send_until_answered(
        self,
        path: str,
        request: dict,
        *,
        read_current_fields: Callable[[], Awaitable[dict]] | None = None,
        timeout: float | None = None,
    ) -> dict:
        """The answer of the app server to ``request``. While the app server does not answer, this
        calls again, each time with the fields that ``read_current_fields`` gives then. It gives up
        when a call fails ``GIVE_UP_SECONDS`` after the first one that failed. The time starts
        again after a call that went on for as long as that, because the app server was up."""
        first_failure = None
        wait = 1
        while True:
            if read_current_fields:
                request = request | await read_current_fields()
            started = time.monotonic()
            try:
                return await self._send(path, request, timeout=timeout)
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

    async def send_route_request(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``RouteRequest``. This calls one time: the
        route can have saved its writes also when no answer comes."""
        return await self._send("/_druks/requests", request, names_release=True)

    async def send_webhook_request(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``WebhookRequest``. This calls one time,
        because the sender of a delivery sends it again."""
        return await self._send("/_druks/webhooks", request, names_release=True)

    async def send_event_request(self, request: dict) -> dict:
        """The answer of the app server to ``request``, an ``EventRequest``. This calls one time."""
        return await self._send("/_druks/events", request, names_release=True)

    async def read_page(self, request: dict) -> dict:
        """The answer of the app server to ``request``, a ``RouteRequest`` for a page."""
        return await self._send("/_druks/pages", request, timeout=READ_SECONDS, names_release=True)

    async def list_summaries(self, request: dict) -> list[dict]:
        """The subjects that ``request``, a ``SummariesRequest``, asks for."""
        answer = await self._send(
            "/_druks/summaries", request, timeout=READ_SECONDS, names_release=True
        )
        return answer["summaries"]

    async def read_page_counts(self, request: dict) -> dict[str, int]:
        """The number beside each page, for ``request``, a ``CountsRequest``."""
        answer = await self._send(
            "/_druks/counts", request, timeout=COUNT_SECONDS, names_release=True
        )
        return answer["counts"]

    async def read_run_rows(self, request: dict) -> list[dict]:
        """What an item of the Inbox shows of each row of ``request``, a ``RowsRequest``."""
        answer = await self._send(
            "/_druks/rows", request, timeout=COUNT_SECONDS, names_release=True
        )
        return answer["rows"]

    async def _send(
        self,
        path: str,
        request: dict | None,
        *,
        timeout: float | None = None,
        method: str = "POST",
        names_release: bool = False,
    ) -> dict:
        """The answer of the app server to ``request``. The whole call can take ``timeout``
        seconds. With none, a step and a route take as long as they need. ``names_release`` adds
        the ``release`` of the app server."""
        await self._is_open.wait()
        url, secret = self.url, self.secret
        if names_release:
            # The app server can be another one after the wait.
            request = request | {"release": self.release}
        body = json.dumps(request).encode() if request else b""
        headers = {
            "Content-Type": "application/json",
            **_get_signature_headers(secret, method, path, body),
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
        if not signature.is_valid_signature(signed, secret, method, path, response.content):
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
