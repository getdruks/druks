import asyncio
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import product

import httpx
import pytest
from druks.api.forwarding import WorkerAwareRoute, served_by_worker
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from redis import Redis
from test_worker_process import (  # noqa: F401  # the fixtures
    ADMIN,
    MEMBER,
    druks_redis,
    installation,
    wait_for,
)

# What a real web answers itself, and what it forwards.
LIST_ROUTES = """
import json

from druks.api.forwarding import Forwarder
from druks.api.server import app
from fastapi.routing import iter_route_contexts

for route in iter_route_contexts(app.routes):
    endpoint = route.endpoint
    is_forwarded = isinstance(endpoint, Forwarder) or hasattr(endpoint, "is_served_by_worker")
    if route.methods or is_forwarded:
        print(json.dumps([route.path, sorted(route.methods or ["GET", "POST"]), is_forwarded]))
"""
PICK_A_BOOK = "/api/apps/reading_list/actions/workflows/pick/start"
STREAMS = {"/api/events/stream", "/api/transcripts/{call}/stream"}


@pytest.fixture(scope="module")
def routes(installation) -> list[tuple[str, str, bool]]:  # noqa: F811
    listed = subprocess.run(
        [sys.executable, "-c", LIST_ROUTES],
        env=installation.env,
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        (method, path, is_forwarded)
        for path, methods, is_forwarded in map(json.loads, listed.stdout.splitlines())
        for method in methods
    ]


@pytest.fixture
def worker(installation) -> Iterator[httpx.Client]:  # noqa: F811
    """A client of the worker itself, past web."""
    status = json.loads(Redis.from_url(installation.env["DRUKS_REDIS_URL"]).get("druks:worker"))
    with httpx.Client(base_url=status["url"], headers=ADMIN, timeout=30) as client:
        yield client


def fill(path: str) -> str:
    """``path`` with an id that nothing has."""
    return re.sub(r"\{(\w+)(:path)?\}", "missing", path)


def ask(client: httpx.Client, method: str, path: str, person: dict) -> tuple:
    # Without the header, the request has no person.
    request = client.build_request(method, path, headers=person)
    if not person:
        del request.headers[next(iter(ADMIN))]
    response = client.send(request)
    content = response.content
    if content and response.headers.get("content-type") == "application/json":
        content = response.json()
    if path.startswith("/api/events") and isinstance(content, dict):
        # A snapshot of the database, which each transaction moves.
        content.pop("cursor", None)
    return response.status_code, response.headers.get("content-type"), content


def begin(client: httpx.Client, path: str, person: dict) -> tuple:
    """What a live stream answers up to its first line."""
    with client.stream("GET", path, headers=person) as response:
        return (
            response.status_code,
            response.headers["content-type"],
            next(response.iter_lines()),
        )


def test_web_forwards_before_it_asks_who_calls(installation, routes, worker):  # noqa: F811
    forwarded = [(method, fill(path)) for method, path, is_forwarded in routes if is_forwarded]
    own = [
        (method, fill(path))
        for method, path, is_forwarded in routes
        # The forwarder of /mcp/* is before the 404 of the same path.
        if not is_forwarded and path != "/mcp/{path:path}"
    ]
    assert ("POST", "/api/runs/missing/retry") in forwarded
    assert ("POST", "/_external/missing") in forwarded

    def ask_nobody(route: tuple[str, str]) -> tuple:
        return ask(installation.client, *route, {})

    with ThreadPoolExecutor(20) as pool:
        for route, answer in zip(forwarded, pool.map(ask_nobody, forwarded), strict=True):
            assert answer == ask(worker, *route, {}), route
            assert answer[0] != 503, route

        installation.stop_worker()
        try:
            # A dependency of the route would answer 401, and never 503.
            for route, answer in zip(forwarded, pool.map(ask_nobody, forwarded), strict=True):
                assert answer[0] == 503, route
                assert answer[2]["error"] == "WORKER_UNAVAILABLE", route
            for route, answer in zip(own, pool.map(ask_nobody, own), strict=True):
                assert answer[0] != 503, (route, answer)
        finally:
            installation.start_worker()


def test_a_marked_route_runs_no_dependency_in_web(monkeypatch):
    def refuse() -> None:
        raise AssertionError("web ran a dependency of a route of the worker")

    class Answer:
        async def __call__(self, scope, receive, send) -> None:
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    router = APIRouter(route_class=WorkerAwareRoute, dependencies=[Depends(refuse)])

    @router.get("/marked")
    @served_by_worker
    async def marked() -> None:
        raise AssertionError("web ran a route of the worker")

    app = FastAPI(dependencies=[Depends(refuse)])
    app.include_router(router, dependencies=[Depends(refuse)])
    monkeypatch.setattr("druks.api.forwarding.forward", Answer())
    monkeypatch.setattr(
        "druks.api.forwarding.get_settings", lambda: type("Web", (), {"role": "web"})
    )

    assert TestClient(app).get("/marked").status_code == 204


def test_web_queues_a_run_while_no_worker_runs(installation):  # noqa: F811
    client, kind = installation.client, "two_process.tick"
    installation.stop_worker()
    try:
        started = time.monotonic()
        refused = client.get("/api/apps/two_process/process")
        waited = time.monotonic() - started
        queued = client.post(f"/api/dashboard/schedules/{kind}/run").raise_for_status()
        run_id = queued.json()["run"]
        time.sleep(1)
        state = installation.read(run_id)["state"]
        assert client.get("/api/apps").is_success
    finally:
        installation.start_worker()

    assert (refused.status_code, refused.headers["retry-after"]) == (503, "2")
    assert refused.json()["state"] in ("stopping", "stopped")
    assert waited >= 2
    assert state in (None, "scheduled")
    installation.wait_for_state(run_id, "finished")


def test_a_worker_that_dies_with_a_request_gives_503(installation):  # noqa: F811
    client = installation.client
    with ThreadPoolExecutor(1) as pool:
        hanging = pool.submit(client.post, "/api/apps/two_process/hang")
        wait_for(lambda: installation.list_done("hanging"))
        installation.stop_worker(at_once=True)
        try:
            response = hanging.result(timeout=10)
        finally:
            installation.start_worker()

    assert (response.status_code, response.json()["error"]) == (503, "WORKER_UNAVAILABLE")
    assert len(installation.list_done("hanging")) == 1


def test_an_agent_calls_a_tool_of_an_app_through_web(installation):  # noqa: F811
    client = installation.client
    token = client.post("/api/auth/personal-tokens", json={"name": "An agent"})
    assert token.is_success, token.text
    transport = StreamableHttpTransport(
        str(client.base_url.join("/mcp")),
        headers={"Authorization": f"Bearer {token.json()['token']}"},
    )

    async def call() -> tuple[set[str], dict]:
        async with Client(transport) as agent:
            tools = {tool.name for tool in await agent.list_tools()}
            greeted = await agent.call_tool("two_process_greet", {"name": "Ada"})
            return tools, greeted.structured_content

    tools, greeted = asyncio.run(call())

    assert {"two_process_greet", "retry_run", "get_gate"} <= tools
    assert (greeted["greeting"], greeted["pid"]) == ("Hello, Ada", installation.worker)


def test_a_webhook_goes_through_web(installation):  # noqa: F811
    body = '{"note":  "through web"}'

    response = installation.client.post(
        "/_external/two_process/notes/", content=body, headers={"X-Delivery": "through-web"}
    )

    assert (response.status_code, response.json()) == (200, {"accepted": True})
    [noted] = installation.list_done("noted")
    assert noted == {"what": "noted", "pid": installation.worker, "body": body}


def test_web_retries_a_run_whose_steps_changed(installation):  # noqa: F811
    client = installation.client
    run_id = client.post("/api/apps/two_process/reorder/page").raise_for_status().json()
    installation.wait_for_state(run_id, "parked")
    (installation.folder / "reordered").touch()
    installation.stop_worker()
    installation.start_worker()
    installation.wait_for_state(run_id, "failed")

    response = client.post(f"/api/runs/{run_id}/retry")

    assert response.status_code == 200, response.text
    installation.wait_for_state(response.json()["run"], "parked")


def test_web_shows_a_question_as_stored_and_the_worker_as_it_is_now(installation):  # noqa: F811
    client = installation.client
    run_id = client.post("/api/apps/two_process/decide/asked").raise_for_status().json()
    parked = installation.wait_for_state(run_id, "parked")

    asked = client.get(f"/api/runs/{run_id}/ask")
    # web serves the cancel itself, and publishes its signal.
    client.post(f"/api/runs/{run_id}/cancel", json={"reason": "Not needed."}).raise_for_status()
    closed = client.get(f"/api/runs/{run_id}/ask")

    assert asked.json() == parked["inputRequest"]
    assert (closed.status_code, closed.json()) == (200, None)


def test_web_and_the_worker_give_one_answer(installation, routes, worker):  # noqa: F811
    web = installation.client
    for person in (ADMIN, MEMBER):
        assert web.get("/api/auth/me", headers=person).is_success
    started = [
        web.post("/api/apps/two_process/decide/shown").raise_for_status().json(),
        web.post("/api/workflows/keep-a-note/start", json={"body": "A plan"}).json()["id"],
        web.post(PICK_A_BOOK, json={"topic": "A name"}).json()["id"],
    ]
    installation.wait_for_state(started[0], "parked")
    installation.wait_for_state(started[1], "finished")
    installation.wait_for_state(started[2], "parked")
    web.post("/api/apps/field_notes/notes", json={"body": "A hedgehog"}).raise_for_status()
    asked = web.post("/api/apps/chat/conversations", json={"body": "Hello"}).raise_for_status()
    runs = f"/api/apps/chat/conversations/{asked.json()['id']}/active-runs"
    # No provider is connected, so the turn of the Bot ends at once.
    wait_for(lambda: not web.get(runs).raise_for_status().json())
    team = {"name": "Readers", "apps": ["reading_list"], "memberIds": []}
    web.post("/api/teams", json=team).raise_for_status()

    def select(statement: str) -> list[str]:
        return [str(value) for (value,) in installation.select(f"{statement} LIMIT 3")]

    ids = defaultdict(
        list,
        run=started,
        name=["keep-a-note"],
        file_name=["keep-a-note.yaml", "reading-list.yaml"],
        kind=["two_process.tick"],
        account_id=select("SELECT id FROM accounts"),
        conversation_id=select("SELECT id FROM chat_conversations"),
        notification_id=select("SELECT id FROM notifications"),
        seq=select("SELECT id FROM events"),
        artifact_id=select("SELECT id FROM agent_call_artifacts"),
        agent_id=select("SELECT id FROM agents"),
        team_id=select("SELECT id FROM teams"),
        pat_id=select("SELECT id FROM personal_access_tokens"),
    )
    questions = [
        ("GET", f"/api/workflows/keep-a-note/runs?before={started[1]}"),
        ("GET", "/api/events?app=two_process"),
    ]
    for method, path, is_forwarded in routes:
        if is_forwarded or path in STREAMS:
            continue
        questions.append((method, fill(path)))
        names = re.findall(r"\{(\w+)(?::path)?\}", path)
        if method == "GET" and names:
            for values in product(*(ids[name] for name in names)):
                real = path
                for name, value in zip(names, values, strict=True):
                    real = re.sub(rf"\{{{name}(:path)?\}}", value, real)
                questions.append((method, real))

    different, broken = [], []
    for person in (ADMIN, MEMBER):
        for question in questions:
            # A run that started above can still write an event between two answers.
            for _ in range(3):
                answers = ask(web, *question, person), ask(worker, *question, person)
                if answers[0] == answers[1]:
                    break
                time.sleep(1)
            else:
                different.append((question, person, *answers))
            if answers[0][0] >= 500:
                broken.append((question, person, answers[0]))
        for stream in map(fill, STREAMS):
            assert begin(web, stream, person) == begin(worker, stream, person)
    assert not different
    assert not broken
    assert len(questions) > 150
