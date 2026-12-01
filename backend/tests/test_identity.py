import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import IDENTITY_HEADER, connect_provider, header_client
from druks.accounts.constants import SINGLE_OPERATOR_USERNAME
from druks.accounts.dependencies import resolve_single_operator
from druks.accounts.enums import AccountKind, Role
from druks.accounts.exceptions import AuthConfigurationError
from druks.accounts.models import Account, PersonalAccessToken
from druks.chat.models import Conversation
from druks.harnesses import providers
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.testing import configure_app_for_test, make_settings
from druks.workflows import Instruction
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _no_usage_poll(monkeypatch):
    # A connect polls the new subscription's usage, which would call the provider.
    monkeypatch.setattr(providers.Provider, "poll_usage", AsyncMock())


def _client(tmp_path: Path, **settings_overrides) -> TestClient:
    app = configure_app_for_test(
        settings=make_settings(tmp_path, **settings_overrides), authenticated=False
    )
    return TestClient(app)


def _grant(email: str = "me@example.com") -> dict:
    return {
        "access_token": "AT",
        "refresh_token": "RT",
        "expires_in": 28800,
        "scope": "user:profile",
        "account": {"email_address": email},
    }


def _mock_exchange(monkeypatch, grant: dict):
    async def fake_post(self, url, **_kwargs):
        return httpx.Response(200, text=json.dumps(grant), request=httpx.Request("POST", url))

    monkeypatch.setattr(providers.httpx.AsyncClient, "post", fake_post)


def _connect(
    client: TestClient,
    monkeypatch,
    *,
    provider: str = "anthropic",
    email: str = "me@example.com",
    headers: dict[str, str] | None = None,
):
    if provider == "openai":
        _mock_exchange_codex(monkeypatch, email=email)
    start = client.post(f"/api/providers/{provider}/connection/start", headers=headers)
    assert start.status_code == 200
    if provider == "anthropic":
        _mock_exchange(monkeypatch, _grant(email))
    else:
        return client.post(
            f"/api/providers/{provider}/connection/check",
            json={"connectionId": start.json()["connectionId"]},
            headers=headers,
        )
    return client.post(
        f"/api/providers/{provider}/connection/complete",
        json={"code": "thecode", "connectionId": start.json()["connectionId"]},
        headers=headers,
    )


def _mock_exchange_codex(monkeypatch, *, email: str):
    claims = {
        "https://api.openai.com/auth": {"chatgpt_account_id": "acc-1"},
        "https://api.openai.com/profile": {"email": email},
        "exp": 4102444800,
    }
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    async def fake_post(self, url, **_kwargs):
        if url.endswith("/usercode"):
            grant = {"device_auth_id": "device-id", "user_code": "ABCD-EFGH", "interval": "1"}
        elif url.endswith("/deviceauth/token"):
            grant = {"authorization_code": "approved", "code_verifier": "verifier"}
        else:
            grant = {
                "access_token": f"{header}.{payload}.sig",
                "refresh_token": "RT",
                "id_token": "ID",
            }
        return httpx.Response(200, json=grant, request=httpx.Request("POST", url))

    monkeypatch.setattr(providers.httpx.AsyncClient, "post", fake_post)


async def test_header_mode_requires_exactly_one_nonblank_assertion(tmp_path, druks_db):
    with header_client(tmp_path) as client:
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/settings").status_code == 401
        assert client.get("/api/auth/me", headers={IDENTITY_HEADER: "   "}).status_code == 401
        two = client.get(
            "/api/auth/me",
            headers=[(IDENTITY_HEADER, "a@example.com"), (IDENTITY_HEADER, "b@example.com")],
        )
        assert two.status_code == 401
    assert not await Account.list_operators(druks_db)


async def test_an_asserted_email_open_enrolls_once_across_case_variants(tmp_path, druks_db):
    with header_client(tmp_path) as client:
        first = client.get("/api/auth/me", headers={IDENTITY_HEADER: "  Op@Example.com "})
        assert first.status_code == 200
        body = first.json()
        assert body["authMode"] == "header"
        assert body["account"]["username"] == "Op@Example.com"
        assert body["onboardingRequired"] is True

        again = client.get("/api/auth/me", headers={IDENTITY_HEADER: "op@example.COM"})
        assert again.json()["account"]["id"] == body["account"]["id"]
    assert len(await Account.list_operators(druks_db)) == 1


async def test_first_operator_is_admin_and_later_operators_are_members(tmp_path, druks_db):
    first = await Account.get_or_create(druks_db, "first@example.com")
    second = await Account.get_or_create(druks_db, "second@example.com")

    assert first.role == Role.ADMIN
    assert second.role == Role.MEMBER
    with header_client(tmp_path) as client:
        headers = {IDENTITY_HEADER: first.username}
        assert client.get("/api/auth/me", headers=headers).json()["account"]["role"] == "admin"
        response = client.get("/api/auth/accounts", headers=headers)
        roles = [account["role"] for account in response.json()]
        assert roles == ["admin", "member"]


async def test_only_an_admin_browser_identity_can_change_roles(tmp_path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=admin.id, name="admin")

    with header_client(tmp_path) as client:
        member_response = client.patch(
            f"/api/auth/accounts/{member.id}",
            json={"role": "admin"},
            headers={IDENTITY_HEADER: member.username},
        )
        bearer_response = client.patch(
            f"/api/auth/accounts/{member.id}",
            json={"role": "admin"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert member_response.status_code == 403
    assert bearer_response.status_code == 401


async def test_shared_settings_require_an_admin_browser_identity(tmp_path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=admin.id, name="admin")

    with header_client(tmp_path) as client:
        member_response = client.patch(
            "/api/settings",
            json={"includeApps": True},
            headers={IDENTITY_HEADER: member.username},
        )
        admin_response = client.patch(
            "/api/settings",
            json={"includeApps": True},
            headers={IDENTITY_HEADER: admin.username},
        )
        bearer_response = client.patch(
            "/api/settings",
            json={"includeApps": False},
            headers={"Authorization": f"Bearer {token}"},
        )
        personal_response = client.patch(
            "/api/settings/personal",
            json={"timezone": "Europe/Madrid"},
            headers={IDENTITY_HEADER: member.username},
        )
        install_response = client.get(
            "/api/oauth/github/install", headers={IDENTITY_HEADER: member.username}
        )

    assert member_response.status_code == 403
    assert admin_response.status_code == 200
    assert admin_response.json()["includeApps"]
    assert bearer_response.status_code == 401
    assert personal_response.status_code == 200
    assert personal_response.json()["timezone"] == "Europe/Madrid"
    assert install_response.status_code == 403


async def test_role_changes_keep_an_admin_and_reject_bot_accounts(tmp_path, druks_db):
    first = await Account.get_or_create(druks_db, "first@example.com")
    second = await Account.get_or_create(druks_db, "second@example.com")
    bot = await Account.create_for_bot(druks_db, AccountKind.BOT)

    with header_client(tmp_path) as client:
        headers = {IDENTITY_HEADER: first.username}
        refused = client.patch(
            f"/api/auth/accounts/{first.id}", json={"role": "member"}, headers=headers
        )
        promoted = client.patch(
            f"/api/auth/accounts/{second.id}", json={"role": "admin"}, headers=headers
        )
        demoted = client.patch(
            f"/api/auth/accounts/{first.id}", json={"role": "member"}, headers=headers
        )
        bot_response = client.patch(
            f"/api/auth/accounts/{bot.id}",
            json={"role": "admin"},
            headers={IDENTITY_HEADER: second.username},
        )

    assert refused.status_code == 409
    assert promoted.json()["role"] == "admin"
    assert demoted.json()["role"] == "member"
    assert not bot.role
    assert bot_response.status_code == 404


async def test_only_the_request_that_enrolls_an_operator_starts_set_up_druks(tmp_path, druks_db):
    existing = await Account.get_or_create(druks_db, "existing@example.com")
    bot = await Account.create_for_bot(druks_db, AccountKind.BOT)
    with header_client(tmp_path) as client:
        first = client.get("/api/auth/me", headers={IDENTITY_HEADER: "new@example.com"}).json()
        again = client.get("/api/auth/me", headers={IDENTITY_HEADER: "new@example.com"}).json()
        known = client.get("/api/auth/me", headers={IDENTITY_HEADER: existing.username}).json()

    new = await Account.get_for_username(druks_db, "new@example.com")
    [onboarding] = await Conversation.list_for_account(druks_db, new)
    assert (onboarding.title, onboarding.is_onboarding) == ("Set up Druks", True)
    assert first["onboardingConversationId"] == again["onboardingConversationId"] == onboarding.id
    assert not known["onboardingConversationId"]
    for account in (existing, bot):
        assert not await Conversation.list_for_account(druks_db, account)


async def test_a_request_that_loses_the_enrollment_race_starts_no_second_set_up_druks(
    tmp_path, druks_db, monkeypatch
):
    headers = {IDENTITY_HEADER: "op@example.com"}
    with header_client(tmp_path) as client:
        first = client.get("/api/auth/me", headers=headers).json()

        # The pre-read misses, as it does before a concurrent request commits.
        async def _miss(cls, session, username):
            return None

        monkeypatch.setattr(Account, "get_for_username", classmethod(_miss))
        second = client.get("/api/auth/me", headers=headers).json()

    assert second["account"] == first["account"]
    assert second["onboardingConversationId"] == first["onboardingConversationId"]


async def test_enrollment_and_its_welcome_commit_together(tmp_path, druks_db, monkeypatch):
    monkeypatch.setattr(
        Conversation, "create_message", AsyncMock(side_effect=RuntimeError("no welcome"))
    )
    with header_client(tmp_path) as client, pytest.raises(RuntimeError, match="no welcome"):
        client.get("/api/auth/me", headers={IDENTITY_HEADER: "op@example.com"})

    assert not await Account.list_operators(druks_db)


async def test_get_or_create_losing_the_insert_race_still_converges(druks_db, monkeypatch):
    existing = await Account.get_or_create(druks_db, "race@example.com")

    # The pre-read misses, so the insert hits ON CONFLICT DO NOTHING.
    async def _miss(cls, session, username):
        return None

    monkeypatch.setattr(Account, "get_for_username", classmethod(_miss))
    assert (await Account.get_or_create(druks_db, "Race@example.com")).id == existing.id
    assert len(await Account.list_operators(druks_db)) == 1


async def test_a_valid_pat_wins_over_a_conflicting_header(tmp_path, druks_db):
    agent = await Account.get_or_create(druks_db, "agent@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=agent.id, name="agent")
    with header_client(tmp_path) as client:
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token}", IDENTITY_HEADER: "op@example.com"},
        )
        assert response.status_code == 200
        assert response.json()["account"]["username"] == "agent@example.com"
    assert not await Account.get_for_username(druks_db, "op@example.com")


async def test_onboarding_clears_once_the_account_has_a_connection(tmp_path, druks_db):
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    with header_client(tmp_path) as client:
        body = client.get("/api/auth/me", headers={IDENTITY_HEADER: "op@example.com"}).json()
    assert body["onboardingRequired"] is False


async def test_none_mode_ignores_a_present_identity_header(tmp_path, druks_db):
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    with _client(tmp_path) as client:
        body = client.get("/api/auth/me", headers={IDENTITY_HEADER: "intruder@example.com"}).json()
    assert body["authMode"] == "none"
    assert body["account"]["username"] == "op@example.com"
    assert not await Account.get_for_username(druks_db, "intruder@example.com")


async def test_the_first_visit_enrolls_the_one_operator_of_none_mode(tmp_path, druks_db):
    # Startup checks the operators with the same read, and it enrolls nobody.
    assert not await resolve_single_operator(druks_db)
    assert not await Account.list_operators(druks_db)

    with _client(tmp_path) as client:
        first = client.get("/api/auth/me").json()
        again = client.get("/api/auth/me").json()
        settings = client.get("/api/settings")

    assert first["account"]["username"] == SINGLE_OPERATOR_USERNAME
    assert first["account"]["role"] == "admin"
    assert first["account"]["isDefault"] is True
    assert first["onboardingRequired"] is True
    assert again == first
    assert settings.status_code == 200
    [operator] = await Account.list_operators(druks_db)
    assert operator.id == first["account"]["id"]
    onboarding = await Conversation.get_onboarding(druks_db, operator.id)
    assert onboarding.id == first["onboardingConversationId"]


async def test_none_one_resolves_the_operator(tmp_path, druks_db):
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    with _client(tmp_path) as client:
        body = client.get("/api/auth/me").json()
        assert body["account"]["username"] == "op@example.com"
        assert body["onboardingRequired"] is False
        assert client.get("/api/settings").status_code == 200


@pytest.mark.parametrize(
    ("reason", "onboarding_required"), [("invalid_grant", False), ("user", True)]
)
async def test_onboarding_after_the_only_subscription_is_revoked(
    tmp_path, druks_db, reason, onboarding_required
):
    subscription = await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}}
    )
    await subscription.revoke(reason)

    with _client(tmp_path) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["onboardingRequired"] is onboarding_required


async def test_none_multi_refuses_requests_and_startup(tmp_path, druks_db):
    await Account.get_or_create(druks_db, "one@example.com")
    await Account.get_or_create(druks_db, "two@example.com")
    with _client(tmp_path) as client:
        assert client.get("/api/settings").status_code == 503
    # Startup runs the same check.
    with pytest.raises(AuthConfigurationError):
        await resolve_single_operator(druks_db)


async def test_a_connect_in_none_mode_keeps_the_operator(tmp_path, monkeypatch, druks_db):
    with _client(tmp_path) as client:
        operator = client.get("/api/auth/me").json()["account"]
        response = _connect(client, monkeypatch, email="me@example.com")
        after = client.get("/api/auth/me").json()

    assert response.status_code == 200
    assert response.json() == operator
    assert "set-cookie" not in response.headers
    assert after["account"] == operator
    assert after["onboardingRequired"] is False
    assert not await Account.get_for_username(druks_db, "me@example.com")
    subscription = await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), operator["id"]
    )
    assert subscription.identity["email"] == "me@example.com"


async def test_a_pasted_key_is_the_providers_and_names_its_paster(tmp_path, druks_db):
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/providers/anthropic/key",
            json={"key": "  api-key-value  "},
            headers={IDENTITY_HEADER: "operator@example.com"},
        )

    assert response.status_code == 200
    assert response.json()["keyTail"] == "alue"
    assert response.json()["updatedBy"]["username"] == "operator@example.com"
    assert "api-key-value" not in response.text
    account = await Account.get_for_username(druks_db, "operator@example.com")
    assert not await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), account.id
    )
    stored = await VaultSecret.lookup(druks_db, SecretKind.STATIC, Audience.provider("anthropic"))
    assert stored.secrets["value"] == "api-key-value"
    assert stored.identity["pasted_by"] == account.id


async def test_a_key_alone_finishes_onboarding(tmp_path, druks_db):
    with header_client(tmp_path) as client:
        headers = {IDENTITY_HEADER: "operator@example.com"}
        assert client.get("/api/auth/me", headers=headers).json()["onboardingRequired"] is True
        client.post("/api/providers/anthropic/key", json={"key": "sk"}, headers=headers)
        assert client.get("/api/auth/me", headers=headers).json()["onboardingRequired"] is False


async def test_a_second_pasted_key_replaces_the_first(tmp_path, druks_db):
    await Account.get_or_create(druks_db, "first@example.com")
    second = await Account.get_or_create(druks_db, "second@example.com")
    await second.set_role(Role.ADMIN)
    with header_client(tmp_path) as client:
        for who, key in (("first@example.com", "key-one"), ("second@example.com", "key-two")):
            response = client.post(
                "/api/providers/anthropic/key",
                json={"key": key},
                headers={IDENTITY_HEADER: who},
            )
            assert response.status_code == 200

    [stored] = await VaultSecret.list_keys(druks_db)
    assert stored.secrets["value"] == "key-two"
    assert (
        await druks_db.get(Account, stored.identity["pasted_by"])
    ).username == "second@example.com"


async def test_api_key_connect_requires_a_declared_kind(tmp_path, druks_db, monkeypatch):
    monkeypatch.setattr(OpenAiProvider, "billing_options", frozenset({"subscription"}))
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/providers/openai/key",
            json={"key": "api-key-value"},
            headers={IDENTITY_HEADER: "operator@example.com"},
        )

    assert response.status_code == 422


async def test_api_key_connect_rejects_an_empty_key(tmp_path, druks_db):
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/providers/anthropic/key",
            json={"key": "   "},
            headers={IDENTITY_HEADER: "operator@example.com"},
        )

    assert response.status_code == 422


async def test_a_connect_survives_a_failed_catalog_refresh(tmp_path, monkeypatch, druks_db):
    async def _refresh_boom(cls):
        raise RuntimeError("picker flush failed")

    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", classmethod(_refresh_boom))
    with _client(tmp_path) as client:
        response = _connect(client, monkeypatch, email="me@example.com")
        assert response.status_code == 200
    account = await Account.get_for_username(druks_db, SINGLE_OPERATOR_USERNAME)
    assert await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), account.id
    )


async def test_a_bound_connect_cannot_complete_under_another_operator(
    tmp_path, monkeypatch, druks_db
):
    with header_client(tmp_path) as client:
        start = client.post(
            "/api/providers/anthropic/connection/start",
            headers={IDENTITY_HEADER: "alice@example.com"},
        )
        _mock_exchange(monkeypatch, _grant("seat@corp.com"))
        response = client.post(
            "/api/providers/anthropic/connection/complete",
            json={"code": "thecode", "connectionId": start.json()["connectionId"]},
            headers={IDENTITY_HEADER: "bob@example.com"},
        )
        assert response.status_code == 422
        assert "different operator" in response.json()["detail"]
    assert not await VaultSecret.list_subscriptions(druks_db)


async def test_first_account_remains_default_after_other_connections(
    tmp_path, monkeypatch, druks_db
):
    with header_client(tmp_path) as client:
        _connect(
            client,
            monkeypatch,
            email="seat@corp.com",
            headers={IDENTITY_HEADER: "first@example.com"},
        )
        first = await Account.get_for_username(druks_db, "first@example.com")
        assert (await Account.get_default(druks_db)).id == first.id
        _connect(
            client,
            monkeypatch,
            provider="openai",
            email="other-seat@corp.com",
            headers={IDENTITY_HEADER: "second@example.com"},
        )
    assert (await Account.get_default(druks_db)).id == first.id


async def test_reconnect_records_provider_email_but_keeps_the_operator(
    tmp_path, monkeypatch, druks_db
):
    with header_client(tmp_path) as client:
        response = _connect(
            client,
            monkeypatch,
            provider="openai",
            email="corp-seat@corp.com",
            headers={IDENTITY_HEADER: "me@example.com"},
        )
        assert response.status_code == 200
        assert response.json()["username"] == "me@example.com"
    account = await Account.get_for_username(druks_db, "me@example.com")
    codex = await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("openai"), account.id
    )
    assert codex.identity["email"] == "corp-seat@corp.com"


def test_a_reconnect_starts_a_new_login_lifetime(tmp_path, monkeypatch, druks_db):
    headers = {IDENTITY_HEADER: "me@example.com"}

    def refresh_token_expires_at(client: TestClient, lifetime: timedelta) -> datetime:
        start = client.post("/api/providers/anthropic/connection/start", headers=headers)
        _mock_exchange(
            monkeypatch, {**_grant(), "refresh_token_expires_in": lifetime.total_seconds()}
        )
        client.post(
            "/api/providers/anthropic/connection/complete",
            json={"code": "thecode", "connectionId": start.json()["connectionId"]},
            headers=headers,
        )
        [subscription] = client.get("/api/providers/subscriptions", headers=headers).json()
        return datetime.fromisoformat(subscription["refreshTokenExpiresAt"])

    with header_client(tmp_path) as client:
        first = refresh_token_expires_at(client, timedelta(days=1))
        assert first - datetime.now(UTC) < timedelta(days=1)
        assert refresh_token_expires_at(client, timedelta(days=28)) - first > timedelta(days=26)


async def test_connection_flow_rejects_a_bearer(tmp_path, druks_db):
    agent = await Account.get_or_create(druks_db, "agent@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=agent.id, name="agent")
    with _client(tmp_path) as client:
        response = client.post(
            "/api/providers/anthropic/connection/start",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 401


def test_the_session_era_routes_are_gone(tmp_path, druks_db):
    with _client(tmp_path) as client:
        gone = [
            client.get("/api/auth/session"),
            client.post("/api/auth/logout"),
            client.post("/api/auth/harnesses/claude/login/start"),
            client.post("/api/auth/harnesses/claude/login/complete"),
        ]
        for response in gone:
            assert response.status_code == 404
            assert "set-cookie" not in response.headers
        assert "set-cookie" not in client.get("/api/auth/me").headers


def test_a_connect_reads_the_new_subscription_s_usage_before_it_wakes_quota_waits(
    tmp_path, monkeypatch
):
    calls: list[str] = []

    async def poll_usage(provider, session, subscription):
        calls.append(f"poll {subscription.identity['email']}")

    async def wake_runs_waiting_for_quota(session):
        calls.append("wake")

    monkeypatch.setattr(providers.Provider, "poll_usage", poll_usage)
    monkeypatch.setattr(Instruction, "wake_runs_waiting_for_quota", wake_runs_waiting_for_quota)
    with _client(tmp_path) as client:
        assert _connect(client, monkeypatch, email="second@example.com").status_code == 200

    assert calls == ["poll second@example.com", "wake"]
