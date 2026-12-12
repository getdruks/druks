from dataclasses import replace
from urllib.parse import parse_qsl

import httpx
from conftest import bind_ambient_session, connect_service
from druks.accounts.models import Account
from druks.mcp.models import McpServer
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.github import Github
from druks.services.oauth import post_revocation


async def test_disconnect_revokes_the_card_and_every_sign_in_of_that_service_only(
    druks_db, druks_client
):
    bind_ambient_session(druks_db)
    card = await connect_service(
        "github", identity={"app_id": "123"}, secrets={"private_key": "private"}
    )
    other = await connect_service(
        "github_reviewer", identity={"app_id": "456"}, secrets={"private_key": "reviewer"}
    )
    await Account.get_or_create(druks_db, "op@example.com")
    account = await Account.get_or_create(druks_db, "one@example.com")
    connection = await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=account.id,
        refresh_token="refresh",
        scopes=[],
    )

    for _ in range(2):
        assert (await druks_client.delete("/api/services/github")).status_code == 204

    for row in (card, other, connection):
        await druks_db.refresh(row)
    assert card.revoked_at
    assert other.is_live
    assert connection.revoked_reason == "service_disconnected"


async def test_a_sign_in_of_a_disconnected_service_ends_at_the_provider(
    druks_db, druks_client, monkeypatch
):
    bind_ambient_session(druks_db)
    posted = []

    def provider(request: httpx.Request) -> httpx.Response:
        posted.append(dict(parse_qsl(request.content.decode())))
        return httpx.Response(200)

    monkeypatch.setattr(
        "druks.services.oauth._http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    monkeypatch.setattr(
        Github.Authentication,
        "sign_in",
        replace(Github.Authentication.sign_in, revocation_endpoint="https://github.test/revoke"),
    )
    await connect_service(
        "github",
        identity={"app_id": "123", "client_id": "client-1"},
        secrets={"private_key": "private", "client_secret": "secret-1"},
    )
    await Account.get_or_create(druks_db, "op@example.com")
    account = await Account.get_or_create(druks_db, "one@example.com")
    connection = await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=account.id,
        refresh_token="refresh",
        scopes=[],
    )

    assert (await druks_client.delete("/api/services/github")).status_code == 204
    await post_revocation(connection.id)

    # The card is revoked, so the call goes out with the client that the sign-in kept.
    assert posted == [
        {
            "token": "refresh",
            "token_type_hint": "refresh_token",
            "client_id": "client-1",
            "client_secret": "secret-1",
        }
    ]


async def test_disconnect_revokes_the_login_its_mcp_server_derived(druks_db, druks_client):
    bind_ambient_session(druks_db)
    login = await connect_service(
        "jira",
        identity={"email": "svc@example.com", "base_url": "https://acme.atlassian.net"},
        secrets={"api_key": "jira-token", "webhook_secret": "hook"},
    )
    await McpServer.create(
        druks_db, name="atlassian", url="https://mcp.atlassian.com/v2/mcp", is_oauth=True
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    derived = await McpServer.store_login(druks_db, "atlassian", login, account.id)

    assert (await druks_client.delete("/api/services/jira")).status_code == 204

    await druks_db.refresh(derived)
    assert derived.revoked_reason == "service_disconnected"
