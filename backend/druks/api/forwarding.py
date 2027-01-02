import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable

import httpx
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from redis.exceptions import RedisError
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from druks.catalog.reader import get_build
from druks.manifests.pointer import HEADER, pointer
from druks.settings import get_settings
from druks.worker import WorkerStatus

from .exceptions import VersionMismatchError, WorkerUnavailableError

logger = logging.getLogger(__name__)

# A worker that restarts is often back before a person sees the error.
_WAIT_SECONDS = 2
_LOOKUP_SECONDS = 0.2
# What one connection says about itself, so it says nothing about the next one. A connection
# can name more in its ``Connection`` header.
_HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
_RELEASE = HEADER.lower().encode()
# What web says to the worker in place of its client.
_OWN = frozenset({b"x-forwarded-for", b"x-forwarded-proto", _RELEASE})


class Forwarder:
    """Sends a request to the worker as it came, and gives back the answer of the worker as it
    comes. An ASGI app, so that it takes a request with any method, body and answer. It
    checks nobody: the worker does, as for a request that it got itself."""

    def __init__(self) -> None:
        # A transport and not a client, because a client keeps the cookies of an answer. Each
        # request gets a connection of its own: the worker can close an idle one just when a
        # request goes out on it, and nobody may send a POST twice.
        self._transport = httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0)
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        framing = {"content-length", "transfer-encoding"} & set(request.headers)
        if len(framing) == 2:
            # They can disagree on where the body ends.
            raise HTTPException(400, "Send Content-Length or Transfer-Encoding, not both.")
        # Set once nothing more reads the body. Only then can ``watch`` read what comes after.
        is_body_over = asyncio.Event()

        async def read_body() -> AsyncIterator[bytes]:
            async for chunk in request.stream():
                yield chunk
            is_body_over.set()

        async def exchange() -> None:
            response = await self._open(request, read_body)
            is_body_over.set()
            # The worker can have a release that someone just installed.
            await pointer.catch_up(response.headers.get(HEADER))
            await self._relay(response, send)

        async def watch() -> None:
            await is_body_over.wait()
            while (await receive())["type"] != "http.disconnect":
                pass

        if not framing:
            is_body_over.set()
        exchanging, watching = asyncio.create_task(exchange()), asyncio.create_task(watch())
        try:
            await asyncio.wait((exchanging, watching), return_when=asyncio.FIRST_COMPLETED)
            if exchanging.done():
                await exchanging
        except ClientDisconnect:
            pass
        finally:
            # A cancelled exchange closes its connection, which tells the worker that the
            # client left.
            exchanging.cancel()
            watching.cancel()
            await asyncio.gather(exchanging, watching, return_exceptions=True)

    async def _open(
        self, request: Request, read_body: Callable[[], AsyncIterator[bytes]]
    ) -> httpx.Response:
        """The answer of the worker, once its status and its headers are here. Waits a moment
        for a worker that is not live. Raises ``WorkerUnavailableError`` when none comes, and
        when it dies with the request: the worker may have done the work, so Druks does not
        send the request again."""
        deadline = time.monotonic() + _WAIT_SECONDS
        while True:
            worker = failure = None
            try:
                worker = await WorkerStatus.read()
            except RedisError as error:
                failure = error
            state = worker.state if worker else "stopped"
            if worker and state == "live":
                if worker.build != get_build():
                    raise VersionMismatchError
                try:
                    return await self._transport.handle_async_request(
                        self._address(request, worker.url, read_body)
                    )
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    # The worker died and its status did not. No byte of the body went out.
                    state = "stopped"
                except httpx.TransportError as error:
                    raise WorkerUnavailableError("stopped") from error
            if time.monotonic() >= deadline:
                if failure:
                    logger.error("web cannot read from Redis where the worker is: %r", failure)
                raise WorkerUnavailableError(state)
            await asyncio.sleep(_LOOKUP_SECONDS)

    def _address(
        self, request: Request, url: str, read_body: Callable[[], AsyncIterator[bytes]]
    ) -> httpx.Request:
        target = request.scope["raw_path"]
        if query := request.scope["query_string"]:
            target += b"?" + query
        headers = [
            (name, value)
            for name, value in _keep_end_to_end(request.scope["headers"])
            if name not in _OWN
        ]
        # The worker believes these, so they say what web found and never what the client wrote.
        if request.client:
            headers.append((b"x-forwarded-for", request.client.host.encode()))
        headers.append((b"x-forwarded-proto", request.scope["scheme"].encode()))
        headers.append((_RELEASE, str(pointer.generation).encode()))
        has_body = {"content-length", "transfer-encoding"} & set(request.headers)
        return httpx.Request(
            request.method,
            url,
            headers=headers,
            content=read_body() if has_body else None,
            # ``target`` keeps the path and the query byte for byte. No limit is on a read:
            # a live stream can say nothing for minutes.
            extensions={"target": target, "timeout": {"connect": _WAIT_SECONDS}},
        )

    async def _relay(self, response: httpx.Response, send: Send) -> None:
        try:
            await send(
                {
                    "type": "http.response.start",
                    "status": response.status_code,
                    "headers": _keep_end_to_end(response.headers.raw),
                }
            )
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
        except httpx.TransportError as error:
            # With no last message the server breaks the connection off, so the client does not
            # take half an answer for a whole one.
            logger.warning("the worker broke off an answer: %r", error)
            return
        finally:
            await response.aclose()
        await send({"type": "http.response.body", "body": b"", "more_body": False})


def _keep_end_to_end(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    headers = [(name.lower(), value) for name, value in headers]
    named = {
        token.strip().lower()
        for name, value in headers
        if name == b"connection"
        for token in value.split(b",")
    }
    # A request must have a Host, so no connection can name it.
    dropped = (_HOP_BY_HOP | named) - {b"host"}
    return [(name, value) for name, value in headers if name not in dropped]


forward = Forwarder()


def served_by_worker(endpoint: Callable) -> Callable:
    """Mark a route of Druks that runs the code of an installed app. ``web`` forwards it
    before any dependency of the route runs. Its router takes ``WorkerAwareRoute``."""
    endpoint.is_served_by_worker = True
    return endpoint


class WorkerAwareRoute(APIRoute):
    """A route that ``web`` forwards when its endpoint has the mark ``served_by_worker``."""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()
        if not getattr(self.endpoint, "is_served_by_worker", False):
            return handle

        async def forward_or_handle(request: Request):
            # Asked for each request, because Python makes the routes before the settings load.
            if get_settings().role == "web":
                return forward
            return await handle(request)

        return forward_or_handle
