import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
from druks.accounts.models import Account, PersonalAccessToken
from druks.api import server as api
from druks.mcp.server import create_mcp_app
from druks.redis import get_client
from druks.testing import configure_app_for_test, make_settings
from fastmcp.client import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import ValidationError
from starlette.routing import Route

BASE_URL = "https://druks.example.com"
CALLBACK = "http://localhost:8765/callback"
VERIFIER = "a" * 43
MANAGER = {
    "name": "Manager",
    "jwks_url": "https://sign-in.example.com/jwks",
    "issuer": "https://sign-in.example.com",
    "audience": "installation",
    "services": ["mcp"],
    "token": "installation-secret",
}
ENDPOINTS = {
    "authorization_endpoint": "https://sign-in.example.com/authorize",
    "token_endpoint": "https://sign-in.example.com/token",
    "identity_endpoint": "https://sign-in.example.com/identity",
}
PERSON = {"id": "person-123", "name": "Test person"}
TOKEN = {"access_token": "person-access-token", "token_type": "Bearer", "expires_in": 7200}


@pytest.fixture
def sign_in_service(monkeypatch):
    service = {"requests": [], "token": TOKEN, "status": 200, "person": PERSON, "is_down": False}
    original_client = httpx2.AsyncClient

    def respond(request):
        service["requests"].append(request)
        if service["is_down"]:
            raise httpx2.ConnectError("The sign-in service is down.", request=request)
        assert request.method == "POST"
        if str(request.url) == ENDPOINTS["token_endpoint"]:
            form = parse_qs(request.content.decode())
            assert form["client_id"] == [MANAGER["audience"]]
            assert form["client_secret"] == [MANAGER["token"]]
            assert "authorization" not in request.headers
            assert form["redirect_uri"] == [f"{BASE_URL}/mcp/auth/callback"]
            assert form["code_verifier"]
            return httpx2.Response(200, json=service["token"])
        assert str(request.url) == ENDPOINTS["identity_endpoint"]
        assert request.headers["authorization"] == f"Bearer {MANAGER['token']}"
        assert parse_qs(request.content.decode()) == {"token": ["person-access-token"]}
        return httpx2.Response(service["status"], json=service["person"])

    def client(**kwargs):
        kwargs.setdefault("transport", httpx2.MockTransport(respond))
        return original_client(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    return service


@pytest.fixture
def restart_mcp(tmp_path, druks_db, monkeypatch, sign_in_service):
    configure_app_for_test(
        settings=make_settings(
            tmp_path,
            manager={**MANAGER, **ENDPOINTS},
            urls={"webhook_host": "druks.example.com"},
        ),
        authenticated=False,
    )
    original_routes = list(api.app.router.routes)
    position = next(
        index for index, route in enumerate(original_routes) if getattr(route, "path", "") == "/mcp"
    )

    def restart():
        mcp_app = create_mcp_app(api.app)
        routes = list(original_routes)
        routes[position : position + 1] = [
            Route("/mcp", mcp_app, methods=["POST", "DELETE"]),
            *[route for route in mcp_app.routes if route.path != "/mcp"],
        ]
        monkeypatch.setattr(api, "mcp_app", mcp_app)
        monkeypatch.setattr(api.app.router, "routes", routes)
        return mcp_app

    restart()
    return restart


@pytest.fixture
async def wire(restart_mcp):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url=BASE_URL
    ) as client:
        yield client


@pytest.fixture
async def authorization(wire):
    registration = await wire.post(
        "/mcp/register",
        json={
            "redirect_uris": [CALLBACK],
            "client_name": "Test assistant",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert registration.status_code == 201
    client_id = registration.json()["client_id"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode()
    response = await wire.get(
        "/mcp/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "state": "assistant-state",
            "code_challenge": challenge.rstrip("="),
            "code_challenge_method": "S256",
            "resource": f"{BASE_URL}/mcp",
        },
    )
    assert response.status_code == 302
    consent_url = response.headers["location"]
    assert urlsplit(consent_url).path == "/mcp/consent"
    consent = await wire.get(consent_url)
    assert consent.status_code == 200
    fields = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', consent.text))
    response = await wire.post(consent_url, data={**fields, "action": "approve"})
    assert response.status_code == 302
    upstream_url = response.headers["location"]
    assert upstream_url.startswith(f"{ENDPOINTS['authorization_endpoint']}?")
    return {
        "client_id": client_id,
        "upstream": parse_qs(urlsplit(upstream_url).query),
    }


@pytest.fixture
async def tokens(wire, authorization):
    callback = await wire.get(
        "/mcp/auth/callback",
        params={"code": "upstream-code", "state": authorization["upstream"]["state"][0]},
    )
    assert callback.status_code == 302
    returned = parse_qs(urlsplit(callback.headers["location"]).query)
    assert returned["state"] == ["assistant-state"]
    response = await wire.post(
        "/mcp/token",
        data={
            "grant_type": "authorization_code",
            "client_id": authorization["client_id"],
            "code": returned["code"][0],
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
        },
    )
    assert response.status_code == 200
    return response.json()


def agent_client(token: str) -> Client:
    def http_client(**kwargs):
        kwargs.pop("verify", None)
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api.app), **kwargs)

    return Client(
        StreamableHttpTransport(f"{BASE_URL}/mcp", auth=token, httpx_client_factory=http_client)
    )


async def test_sign_in_discovery_and_pkce(wire, authorization, tokens, sign_in_service):
    anonymous = await wire.post("/mcp", json={})
    assert anonymous.status_code == 401
    assert (
        f'resource_metadata="{BASE_URL}/.well-known/oauth-protected-resource/mcp"'
        in anonymous.headers["www-authenticate"]
    )
    resource = await wire.get("/.well-known/oauth-protected-resource/mcp")
    assert resource.status_code == 200
    assert resource.json()["resource"] == f"{BASE_URL}/mcp"
    assert resource.json()["authorization_servers"] == [f"{BASE_URL}/mcp"]
    discovery = await wire.get("/.well-known/oauth-authorization-server/mcp")
    assert discovery.status_code == 200
    metadata = discovery.json()
    assert metadata["issuer"] == f"{BASE_URL}/mcp"
    assert metadata["authorization_endpoint"] == f"{BASE_URL}/mcp/authorize"
    assert metadata["token_endpoint"] == f"{BASE_URL}/mcp/token"
    assert metadata["registration_endpoint"] == f"{BASE_URL}/mcp/register"
    upstream = authorization["upstream"]
    assert upstream["client_id"] == [MANAGER["audience"]]
    assert upstream["redirect_uri"] == [f"{BASE_URL}/mcp/auth/callback"]
    assert upstream["code_challenge_method"] == ["S256"]
    _, identity = sign_in_service["requests"]
    assert str(identity.url) == ENDPOINTS["identity_endpoint"]


async def test_person_has_no_operator_tools_or_identity_requests(tokens, sign_in_service):
    sign_in_service["requests"].clear()
    sign_in_service["is_down"] = True
    async with (
        api.app.router.lifespan_context(api.app),
        agent_client(tokens["access_token"]) as client,
    ):
        assert await client.list_tools() == []
        for name in ("get_usage", "cancel_run", "software_factory_start"):
            result = await client.call_tool(name, {}, raise_on_error=False)
            assert result.is_error
    assert sign_in_service["requests"] == []


async def test_person_token_cannot_read_costs(wire, tokens):
    response = await wire.get(
        "/api/apps/chat/services/mcp/costs",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("token", "status", "person"),
    [
        ({"access_token": "person-access-token", "token_type": "Bearer"}, 200, PERSON),
        (TOKEN, 401, PERSON),
        (TOKEN, 200, {"id": "person-123"}),
    ],
)
async def test_sign_in_refusal_issues_no_code(
    wire, authorization, sign_in_service, token, status, person
):
    sign_in_service.update(token=token, status=status, person=person)
    response = await wire.get(
        "/mcp/auth/callback",
        params={"code": "upstream-code", "state": authorization["upstream"]["state"][0]},
    )
    assert response.status_code == 500
    assert "location" not in response.headers


async def test_operator_pat_works_when_sign_in_is_down(restart_mcp, druks_db, sign_in_service):
    account = await Account.get_or_create(druks_db, "operator@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=account.id, name="assistant")
    sign_in_service["is_down"] = True
    async with api.app.router.lifespan_context(api.app), agent_client(token) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert "get_usage" in names
        assert not (await client.call_tool("get_usage", {}, raise_on_error=False)).is_error
    assert sign_in_service["requests"] == []


async def test_sign_in_survives_restart(tokens, restart_mcp):
    async with api.app.router.lifespan_context(api.app):
        pass
    restart_mcp()
    async with (
        api.app.router.lifespan_context(api.app),
        agent_client(tokens["access_token"]) as client,
    ):
        assert await client.list_tools() == []


async def test_sign_in_state_is_encrypted(tokens):
    redis = get_client()
    [key] = [key async for key in redis.scan_iter("mcp-upstream-tokens::*")]
    assert b"person-access-token" not in await redis.get(key)


def test_partial_sign_in_configuration_names_missing_keys(tmp_path):
    with pytest.raises(ValidationError, match="manager.token_endpoint, manager.identity_endpoint"):
        make_settings(
            tmp_path,
            manager={**MANAGER, "authorization_endpoint": ENDPOINTS["authorization_endpoint"]},
        )


async def test_person_identity_lifetime_and_missing_state(tokens):
    proxy = api.mcp_app.state.fastmcp_auth.server
    async with api.app.router.lifespan_context(api.app):
        key = hashlib.sha256(b"person-access-token").hexdigest()
        assert 0 < await get_client().ttl(f"mcp-people::{key}") < TOKEN["expires_in"]
        assert await proxy.storage.get(key=key, collection="mcp-people") == PERSON
        await proxy.storage.delete(key=key, collection="mcp-people")
        assert not await proxy.load_access_token(tokens["access_token"])
