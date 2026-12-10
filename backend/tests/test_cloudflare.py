import json
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest
from cloudflare import AsyncCloudflare
from druks.services.cloudflare import Cloudflare


def _answer(result, status_code=200, **extra):
    """An answer in the envelope every Cloudflare v4 endpoint sends."""
    return httpx.Response(
        status_code,
        json={
            "success": status_code < 400,
            "errors": [] if status_code < 400 else [{"code": 10007, "message": "not found"}],
            "messages": [],
            "result": result,
            **extra,
        },
    )


@pytest.fixture
def cloudflare_api(monkeypatch):
    """Cloudflare behind the SDK, answering each request with ``cloudflare_api.answer``.
    Records the requests it received."""
    api = SimpleNamespace(requests=[], answer=None)

    def handle(request):
        api.requests.append(request)
        return api.answer(request)

    monkeypatch.setattr(
        Cloudflare,
        "get",
        mock.AsyncMock(return_value=SimpleNamespace(identity={"account_id": "acct"})),
    )
    monkeypatch.setattr(
        Cloudflare,
        "get_client",
        mock.AsyncMock(
            side_effect=lambda: AsyncCloudflare(
                api_token="token",
                max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
            )
        ),
    )
    return api


def _calls(api):
    return [
        (request.method, request.url.path.removeprefix("/client/v4")) for request in api.requests
    ]


async def test_a_new_worker_gets_a_placeholder_deployment(
    cloudflare_api, druks_without_remote_config
):
    worker = Cloudflare.Workers("ada-cafe")
    base = f"/accounts/acct/workers/scripts/{worker.name}"

    def answer(request):
        path = request.url.path.removeprefix("/client/v4")
        if path == f"/accounts/acct/workers/workers/{worker.name}":
            return _answer(None, 404)
        if path == f"{base}/versions" and request.method == "GET":
            return _answer({"items": []})
        if path == f"{base}/versions":
            return _answer({"id": "placeholder-version", "resources": {}})
        return _answer({})

    cloudflare_api.answer = answer

    await worker.create()

    assert _calls(cloudflare_api) == [
        ("GET", f"/accounts/acct/workers/workers/{worker.name}"),
        ("POST", "/accounts/acct/workers/workers"),
        ("GET", f"{base}/versions"),
        ("POST", f"{base}/versions"),
        ("POST", f"{base}/deployments"),
    ]
    assert b"Coming soon" in cloudflare_api.requests[3].content
    assert json.loads(cloudflare_api.requests[4].content)["versions"] == [
        {"version_id": "placeholder-version", "percentage": 100}
    ]


async def test_a_worker_with_a_version_keeps_its_deployment(
    cloudflare_api, druks_without_remote_config
):
    def answer(request):
        if request.url.path.endswith("/versions"):
            return _answer({"items": [{"id": "uploaded", "metadata": {}}]})
        return _answer({"id": "ada-cafe"})

    cloudflare_api.answer = answer

    await Cloudflare.Workers("ada-cafe").create()

    assert [method for method, _ in _calls(cloudflare_api)] == ["GET", "GET"]


async def test_a_secret_rides_on_a_new_undeployed_version(
    cloudflare_api, druks_without_remote_config
):
    cloudflare_api.answer = lambda request: _answer({"id": "with-secret", "resources": {}})
    worker = Cloudflare.Workers("ada-cafe")

    await worker.update(secrets={"STRIPE_SECRET_KEY": "sk_test"})

    [uploaded] = cloudflare_api.requests
    assert (uploaded.method, uploaded.url.path) == (
        "POST",
        f"/client/v4/accounts/acct/workers/scripts/{worker.name}/versions",
    )
    assert (
        b'"bindings": [{"type": "secret_text", "name": "STRIPE_SECRET_KEY", "text": "sk_test"}]'
        in uploaded.content
    )


def _databases(*names):
    """D1's list: ``name`` matches as a substring, and pages run until one is empty."""

    def answer(request):
        if request.url.params.get("page", "1") != "1":
            return _answer([])
        return _answer([{"uuid": f"uuid-{name}", "name": name} for name in names])

    return answer


async def test_deleting_a_database_finds_it_by_its_exact_name(
    cloudflare_api, druks_without_remote_config
):
    database = Cloudflare.Databases("ada-cafe")
    listed = _databases(f"{database.name}-old", database.name)
    cloudflare_api.answer = lambda request: (
        listed(request) if request.method == "GET" else _answer(None)
    )

    await database.delete()

    assert _calls(cloudflare_api)[-1] == (
        "DELETE",
        f"/accounts/acct/d1/database/uuid-{database.name}",
    )


async def test_deleting_a_missing_database_is_done(cloudflare_api, druks_without_remote_config):
    cloudflare_api.answer = _databases("ada-bakery")

    await Cloudflare.Databases("ada-cafe").delete()

    assert all(request.method == "GET" for request in cloudflare_api.requests)


async def test_a_query_returns_the_rows_of_its_statement(
    cloudflare_api, druks_without_remote_config
):
    listed = _databases("ada-cafe")
    cloudflare_api.answer = lambda request: (
        listed(request)
        if request.method == "GET"
        else _answer([{"results": [{"id": 1, "email": "a@ada.cafe"}], "success": True}])
    )

    rows = await Cloudflare.query_database("ada-cafe", "SELECT id, email FROM access", [])

    assert rows == [{"id": 1, "email": "a@ada.cafe"}]
    assert json.loads(cloudflare_api.requests[-1].content) == {
        "sql": "SELECT id, email FROM access",
        "params": [],
    }


async def test_deleting_a_bucket_empties_it_first(cloudflare_api, druks_without_remote_config):
    bucket = Cloudflare.Buckets("ada-cafe")
    objects = f"/accounts/acct/r2/buckets/{bucket.name}/objects"

    def answer(request):
        if request.method == "GET":
            return _answer([{"key": "a.mp4"}, {"key": "b.pdf"}], result_info={"cursor": ""})
        return _answer({})

    cloudflare_api.answer = answer

    await bucket.delete()

    assert _calls(cloudflare_api) == [
        ("GET", objects),
        ("DELETE", f"{objects}/a.mp4"),
        ("DELETE", f"{objects}/b.pdf"),
        ("DELETE", f"/accounts/acct/r2/buckets/{bucket.name}"),
    ]


async def test_deleting_a_missing_bucket_is_done(cloudflare_api, druks_without_remote_config):
    cloudflare_api.answer = lambda request: _answer(None, 404)

    await Cloudflare.Buckets("ada-cafe").delete()
