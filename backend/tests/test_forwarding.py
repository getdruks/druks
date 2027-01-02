import asyncio
import gzip
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import druks.redis
import httpx
import pytest
import uvicorn
from conftest import settings_client
from druks.api import forwarding
from druks.api.exceptions import VersionMismatchError, WorkerUnavailableError
from druks.api.forwarding import WorkerAwareRoute, forward
from druks.api.server import _version_mismatch_handler, _worker_unavailable_handler, app
from druks.catalog.exceptions import CatalogMissingError
from druks.catalog.reader import Catalog, get_build
from druks.testing import LoopClients
from druks.worker import _KEY, WorkerStatus
from fastapi.routing import iter_route_contexts
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

# web with nothing but the forwarder, in front of a worker that each test writes.
WEB = Starlette(
    routes=[Route("/{path:path}", forward)],
    exception_handlers={
        WorkerUnavailableError: _worker_unavailable_handler,
        VersionMismatchError: _version_mismatch_handler,
    },
)


@pytest.fixture(autouse=True)
def redis(monkeypatch):
    monkeypatch.setattr(druks.redis, "_client", LoopClients())
    return druks.redis._client


@asynccontextmanager
async def serve(asgi_app, **options) -> AsyncIterator[str]:
    config = uvicorn.Config(asgi_app, host="127.0.0.1", port=0, lifespan="off", **options)
    config.timeout_graceful_shutdown = 1
    server = uvicorn.Server(config)
    sock = config.bind_socket()
    host, port = sock.getsockname()
    serving = asyncio.create_task(server.serve([sock]))
    try:
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        await serving


@asynccontextmanager
async def forwarding_to(worker, **web_options) -> AsyncIterator[httpx.AsyncClient]:
    """A client of ``web`` while ``worker`` is live."""
    async with (
        serve(worker, server_header=False, date_header=False) as url,
        serve(WEB, **web_options) as web,
        httpx.AsyncClient(base_url=web, timeout=20) as client,
    ):
        await say_live(url)
        yield client


async def say_live(url: str, build: str | None = None) -> None:
    status = WorkerStatus(state="live", url=url, build=build or get_build())
    await druks.redis.get_client().set(_KEY, status.model_dump_json())


def answer(handle: Callable[[Request], Awaitable[Response]]):
    return Starlette(
        routes=[Route("/{path:path}", handle, methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])]
    )


async def test_the_worker_gets_the_request_and_the_client_gets_the_answer_byte_for_byte():
    got = {}
    zipped = gzip.compress(b"a page")

    async def handle(request: Request) -> Response:
        got.update(scope=request.scope, body=await request.body())
        response = Response(zipped, status_code=307, headers={"Location": "/next"})
        response.raw_headers += [
            (b"set-cookie", b"a=1"),
            (b"set-cookie", b"b=2"),
            (b"content-encoding", b"gzip"),
            (b"keep-alive", b"timeout=5"),
        ]
        return response

    async with forwarding_to(answer(handle)) as client:
        host = client.base_url.netloc.decode()
        reader, writer = await asyncio.open_connection(client.base_url.host, client.base_url.port)
        writer.write(
            f"PUT /a%2Fb//c%20d?x=1&x=%2B&y HTTP/1.1\r\nHost: {host}\r\n"
            "X-Twice: one\r\nX-Twice: two\r\nAuthorization: Bearer key\r\nCookie: c=3\r\n"
            "TE: trailers\r\nX-Hop: gone\r\nConnection: close, X-Hop\r\n"
            "Content-Length: 4\r\n\r\nbody".encode()
        )
        head, _, body = (await reader.read()).partition(b"\r\n\r\n")
        writer.close()

    scope = got["scope"]
    headers = [(name.decode(), value.decode()) for name, value in scope["headers"]]
    assert (scope["method"], scope["raw_path"]) == ("PUT", b"/a%2Fb//c%20d")
    assert scope["query_string"] == b"x=1&x=%2B&y"
    assert got["body"] == b"body"
    assert [value for name, value in headers if name == "x-twice"] == ["one", "two"]
    assert {"host": host, "authorization": "Bearer key", "cookie": "c=3"}.items() <= dict(
        headers
    ).items()
    assert not {"te", "x-hop", "transfer-encoding"} & dict(headers).keys()
    status, *lines = head.decode().split("\r\n")
    answered = [tuple(line.split(": ", 1)) for line in lines]
    assert status.startswith("HTTP/1.1 307")
    assert body == zipped
    assert [value for name, value in answered if name == "set-cookie"] == ["a=1", "b=2"]
    assert dict(answered)["location"] == "/next"
    assert "keep-alive" not in dict(answered)
    assert [name for name, _ in answered].count("date") == 1


async def test_an_answer_with_no_body_passes():
    async def handle(request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=204)
        return PlainTextResponse("a page")

    async with forwarding_to(answer(handle)) as client:
        head = await client.head("/page")
        deleted = await client.delete("/page")

    assert (head.status_code, head.headers["content-length"], head.content) == (200, "6", b"")
    assert (deleted.status_code, deleted.content) == (204, b"")


async def test_an_upload_reaches_the_worker_while_the_client_still_sends_it():
    arrived = asyncio.Event()

    async def handle(request: Request) -> Response:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            arrived.set()
        return JSONResponse(size)

    async def read_file() -> AsyncIterator[bytes]:
        yield b"first"
        # It ends only when the worker already has the first part.
        await asyncio.wait_for(arrived.wait(), 10)
        yield b"x" * 300_000

    async with forwarding_to(answer(handle)) as client:
        response = await client.post("/upload", content=read_file())

    assert response.json() == 300_005


async def test_a_stream_reaches_the_client_as_it_comes_and_ends_when_the_client_leaves():
    is_first_read, has_left = asyncio.Event(), asyncio.Event()

    async def stream(scope, receive, send) -> None:
        headers = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True})
        await asyncio.wait_for(is_first_read.wait(), 10)
        await send({"type": "http.response.body", "body": b"data: 2\n\n", "more_body": True})
        while (await receive())["type"] != "http.disconnect":
            pass
        has_left.set()

    async with forwarding_to(stream) as client:
        async with client.stream("GET", "/stream") as response:
            lines = response.aiter_lines()
            assert await anext(lines) == "data: 1"
            is_first_read.set()
            assert [await anext(lines), await anext(lines)] == ["", "data: 2"]
        await asyncio.wait_for(has_left.wait(), 10)


@pytest.mark.parametrize("content", [None, b"a body"])
async def test_a_client_that_leaves_before_the_answer_leaves_the_worker_too(content):
    is_asked, has_left = asyncio.Event(), asyncio.Event()

    async def wait(scope, receive, send) -> None:
        is_asked.set()
        while (await receive())["type"] != "http.disconnect":
            pass
        has_left.set()

    async with forwarding_to(wait) as client:
        asking = asyncio.create_task(client.post("/slow", content=content))
        await asyncio.wait_for(is_asked.wait(), 10)
        asking.cancel()
        await asyncio.wait_for(has_left.wait(), 10)


async def who_asks(request: Request) -> Response:
    return JSONResponse(
        {
            "client": request.client.host,
            "scheme": request.url.scheme,
            "forwarded": request.headers.getlist("x-forwarded-for"),
        }
    )


async def test_a_client_cannot_say_who_it_is_or_how_it_came():
    forged = {"X-Forwarded-For": "6.6.6.6", "X-Forwarded-Proto": "https"}

    # No proxy of this web is on the loopback, so web believes nothing that the client says.
    options = {"proxy_headers": True, "forwarded_allow_ips": "127.0.0.1"}
    worker = uvicorn.middleware.proxy_headers.ProxyHeadersMiddleware(answer(who_asks))
    async with forwarding_to(worker, **options | {"forwarded_allow_ips": "10.0.0.1"}) as client:
        unknown = (await client.get("/", headers=forged)).json()
    async with forwarding_to(worker, **options) as client:
        proxied = (await client.get("/", headers=forged)).json()

    assert unknown == {"client": "127.0.0.1", "scheme": "http", "forwarded": ["127.0.0.1"]}
    # The client of this web is its proxy, and the proxy says who asked.
    assert proxied == {"client": "6.6.6.6", "scheme": "https", "forwarded": ["6.6.6.6"]}


async def test_web_waits_a_moment_for_the_worker_and_sends_the_body_once():
    bodies = []

    async def handle(request: Request) -> Response:
        bodies.append(await request.body())
        return PlainTextResponse("done")

    async with (
        serve(answer(handle)) as worker,
        serve(WEB) as web,
        httpx.AsyncClient(base_url=web) as client,
    ):
        # A worker that died: its status is there and nothing listens.
        await say_live("http://127.0.0.1:1")
        asking = asyncio.create_task(client.post("/", content=b"a body"))
        await asyncio.sleep(0.5)
        await say_live(worker)
        response = await asking

    assert (response.status_code, response.text, bodies) == (200, "done", [b"a body"])


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (None, "stopped"),
        (WorkerStatus(state="starting", url="http://127.0.0.1:1", build=""), "starting"),
        (WorkerStatus(state="live", url="http://127.0.0.1:1", build=get_build()), "stopped"),
    ],
)
async def test_web_says_that_no_worker_answers(redis, monkeypatch, status, state):
    monkeypatch.setattr(forwarding, "_WAIT_SECONDS", 0.5)
    if status:
        await redis.set(_KEY, status.model_dump_json())

    async with serve(WEB) as web, httpx.AsyncClient(base_url=web) as client:
        started = asyncio.get_running_loop().time()
        response = await client.post("/", content=b"a body")
        waited = asyncio.get_running_loop().time() - started

    assert response.status_code == 503
    assert response.headers["retry-after"] == "2"
    assert (response.json()["error"], response.json()["state"]) == ("WORKER_UNAVAILABLE", state)
    assert waited >= 0.5


async def test_web_does_not_ask_a_worker_of_another_build():
    async def handle(request: Request) -> Response:
        raise AssertionError("the worker got the request")

    async with forwarding_to(answer(handle)) as client:
        await say_live("http://127.0.0.1:1", build="another")
        response = await client.get("/")

    assert (response.status_code, response.json()["error"]) == (503, "VERSION_MISMATCH")


async def test_a_worker_that_dies_with_the_request_gives_503_and_gets_it_once():
    asked = 0

    async def die(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal asked
        asked += 1
        await reader.readuntil(b"\r\n\r\n")
        writer.close()

    server = await asyncio.start_server(die, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()
    async with server, serve(WEB) as web, httpx.AsyncClient(base_url=web) as client:
        await say_live(f"http://{host}:{port}")
        response = await client.post("/", content=b"a body")

    assert (response.status_code, response.json()["error"]) == (503, "WORKER_UNAVAILABLE")
    assert asked == 1


async def test_a_worker_that_dies_in_its_answer_breaks_the_answer_off():
    async def die(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\nhalf\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(die, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()
    async with server, serve(WEB) as web, httpx.AsyncClient(base_url=web) as client:
        await say_live(f"http://{host}:{port}")
        # The client must not take half an answer for a whole one.
        with pytest.raises(httpx.RemoteProtocolError):
            await client.get("/")


def test_web_says_that_the_worker_starts_while_nothing_describes_the_apps(monkeypatch, tmp_path):
    async def read_nothing(session):
        raise CatalogMissingError("a-release")

    with settings_client(tmp_path) as client:
        monkeypatch.setattr(Catalog, "current", read_nothing)
        response = client.get("/api/apps")

    assert (response.status_code, response.headers["retry-after"]) == (503, "2")
    assert (response.json()["error"], response.json()["state"]) == (
        "WORKER_UNAVAILABLE",
        "starting",
    )


def test_a_mark_is_on_a_route_that_reads_it():
    marked = [
        route
        for route in iter_route_contexts(app.routes)
        if getattr(getattr(route, "endpoint", None), "is_served_by_worker", False)
    ]

    assert marked
    for route in marked:
        assert isinstance(route.original_route, WorkerAwareRoute), route.path
