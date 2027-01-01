from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import IDENTITY_HEADER, connect_provider, header_client
from druks.accounts.models import Account
from druks.harnesses import directory
from druks.harnesses.constants import API_KEY, LOGIN, SETUP_TOKEN
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import AnthropicProvider
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.testing import configure_app_for_test, make_settings
from druks.workflows import Instruction
from fastapi.testclient import TestClient

_OPUS = {"id": "anthropic/claude-opus-4-7", "label": "Claude Opus 4.7"}


def _build_client(tmp_path: Path) -> TestClient:
    return TestClient(configure_app_for_test(settings=make_settings(tmp_path)))


def test_list_carries_billing_options_and_no_connection(tmp_path: Path):
    with _build_client(tmp_path) as client:
        providers = {provider["id"]: provider for provider in client.get("/api/providers").json()}
    assert list(providers) == ["anthropic", "openai"]
    assert providers["anthropic"]["billingOptions"] == ["api_key", "subscription"]
    assert providers["anthropic"]["signIn"] == "login"
    assert providers["openai"]["billingOptions"] == ["api_key", "subscription"]
    assert providers["openai"]["signIn"] == "login"
    assert providers["openai"]["label"] == "OpenAI"


async def test_list_shows_only_the_requesting_accounts_login(tmp_path: Path, druks_db):
    await connect_provider(
        AnthropicProvider,
        {"claudeAiOauth": {"accessToken": "x"}},
        provider_email="someone-else@example.com",
    )
    settings = make_settings(tmp_path, identity={"mode": "header", "header": "X-Edge-Email"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        response = client.get(
            "/api/providers/subscriptions", headers={"X-Edge-Email": "op@example.com"}
        )
    assert response.json() == []


async def test_keys_list_the_installations_keys_for_every_account(tmp_path: Path, druks_db):
    ops = await Account.get_or_create(druks_db, "ops@example.com")
    stored = await VaultSecret.paste(
        druks_db, Audience.provider("openai"), "sk-openai-4f2a", pasted_by=ops
    )
    with _build_client(tmp_path) as client:
        [key] = client.get("/api/providers/keys").json()
    assert key == {
        "provider": "openai",
        "keyTail": "4f2a",
        "updatedBy": {
            "id": ops.id,
            "username": "ops@example.com",
            "isDefault": True,
            "role": "admin",
        },
        "updatedAt": stored.updated_at.isoformat().replace("+00:00", "Z"),
        "settings": {},
        "managed": False,
    }


async def test_logins_report_the_provider_identity(tmp_path: Path, druks_db):
    await VaultSecret.store(
        druks_db,
        SecretKind.SUBSCRIPTION,
        Audience.provider("anthropic"),
        account_id=(await Account.get_or_create(druks_db, "op@example.com")).id,
        secrets={"claudeAiOauth": {"accessToken": "x"}},
        identity={"email": "seat@corp.com"},
        expires_at=None,
    )
    with _build_client(tmp_path) as client:
        [subscription] = client.get("/api/providers/subscriptions").json()
    assert subscription.pop("updatedAt")
    assert subscription == {
        "provider": "anthropic",
        "providerEmail": "seat@corp.com",
        "expiresAt": None,
        "refreshTokenExpiresAt": None,
        "lastRefreshedAt": None,
        "connected": True,
        "revokedAt": None,
        "revokedReason": "",
    }


async def test_logins_read_an_expired_token_as_not_connected(tmp_path: Path, druks_db):
    await VaultSecret.store(
        druks_db,
        SecretKind.SUBSCRIPTION,
        Audience.provider("anthropic"),
        account_id=(await Account.get_or_create(druks_db, "op@example.com")).id,
        secrets={"claudeAiOauth": {"accessToken": "x"}},
        identity={"email": "seat@corp.com"},
        expires_at=datetime.now(UTC) - timedelta(hours=1),
    )
    with _build_client(tmp_path) as client:
        [subscription] = client.get("/api/providers/subscriptions").json()
    assert subscription["connected"] is False


async def test_revoked_subscription_keeps_its_facts_for_its_owner(tmp_path: Path, druks_db):
    mine = await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    await mine.update_secrets(dict(mine.secrets), expires_at=None)
    await mine.revoke("invalid_grant")
    other = await connect_provider(
        AnthropicProvider,
        {"claudeAiOauth": {"accessToken": "y"}},
        provider_email="someone-else@example.com",
    )
    await other.revoke("invalid_grant")
    assert not await VaultSecret.list_subscriptions(druks_db)

    with _build_client(tmp_path) as client:
        [subscription] = client.get("/api/providers/subscriptions").json()

    assert subscription == {
        "provider": "anthropic",
        "providerEmail": mine.identity["email"],
        "expiresAt": None,
        "refreshTokenExpiresAt": None,
        "updatedAt": mine.updated_at.isoformat().replace("+00:00", "Z"),
        "lastRefreshedAt": mine.last_refreshed_at.isoformat().replace("+00:00", "Z"),
        "connected": False,
        "revokedAt": mine.revoked_at.isoformat().replace("+00:00", "Z"),
        "revokedReason": "invalid_grant",
    }


async def test_disconnect_removes_only_the_requesting_accounts_login_and_chat_subscription(
    tmp_path: Path, druks_db
):
    mine = await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    other = await connect_provider(
        AnthropicProvider,
        {"claudeAiOauth": {"accessToken": "y"}},
        provider_email="someone-else@example.com",
    )
    mine_id, other_id = mine.id, other.id
    account = await Account.get_or_create(druks_db, "op@example.com")
    await account.update_preferences(chat_subscription="anthropic")
    with _build_client(tmp_path) as client:
        assert client.delete("/api/providers/anthropic/connection").status_code == 204
        assert client.get("/api/providers/subscriptions").json() == []
    # The request revoked in its own session. reload reads past this identity map.
    assert not await VaultSecret.reload(druks_db, mine_id)
    assert await VaultSecret.reload(druks_db, other_id)
    await druks_db.refresh(account)
    assert account.chat_subscription is None


async def test_removing_the_key_removes_its_model_list_and_leaves_every_login(
    tmp_path: Path, druks_db
):
    mine = await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    await Account.get_or_create(druks_db, "op@example.com")
    await VaultSecret.paste(
        druks_db,
        Audience.provider("anthropic"),
        "sk-shared",
        pasted_by=await Account.get_or_create(druks_db, "ops@example.com"),
    )
    for credential_type in (API_KEY, LOGIN):
        await ProviderCatalog.create(
            druks_db, "anthropic", [_OPUS], label="Anthropic", credential_type=credential_type
        )
    mine_id = mine.id
    with _build_client(tmp_path) as client:
        response = client.delete("/api/providers/anthropic/key")
    assert response.status_code == 204
    assert await VaultSecret.list_keys(druks_db) == []
    assert await VaultSecret.reload(druks_db, mine_id)
    assert not await ProviderCatalog.lookup(druks_db, "anthropic")
    assert await ProviderCatalog.lookup(druks_db, "anthropic", LOGIN)


async def test_a_key_from_druks_toml_cannot_be_replaced_or_removed(tmp_path: Path, druks_db):
    await VaultSecret.store(
        druks_db,
        SecretKind.STATIC,
        Audience.provider("openrouter"),
        secrets={"value": "sk-or-file"},
        identity={"settings": {}, "managed": True},
    )
    models = [{"id": "openrouter/openai/gpt-5.5", "label": "GPT-5.5"}]
    await ProviderCatalog.create(druks_db, "openrouter", models, label="OpenRouter")
    with _build_client(tmp_path) as client:
        replaced = client.post("/api/providers/openrouter/key", json={"key": "sk-or-pasted"})
        removed = client.delete("/api/providers/openrouter/key")
        [key] = client.get("/api/providers/keys").json()

    assert (replaced.status_code, removed.status_code) == (409, 409)
    assert "druks.toml configures this provider" in replaced.json()["detail"]
    assert (key["managed"], key["updatedBy"]) == (True, None)
    [row] = await VaultSecret.list_keys(druks_db)
    assert row.secrets == {"value": "sk-or-file"}
    assert await ProviderCatalog.lookup(druks_db, "openrouter")


def _stub_directory(monkeypatch, catalogs: dict[str, list[dict]]) -> None:
    async def fetch_catalogs():
        return catalogs

    async def check_key(provider_id, key, settings):
        pass

    monkeypatch.setattr(directory, "fetch_catalogs", fetch_catalogs)
    monkeypatch.setattr(directory, "check_key", check_key)


@pytest.mark.parametrize("provider", ["anthropic", "groq"])
def test_a_pasted_key_wakes_the_runs_that_wait_for_credit(tmp_path: Path, monkeypatch, provider):
    _stub_directory(monkeypatch, {"groq": [{"id": "groq/llama-4", "label": "Llama 4"}]})
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    wake = AsyncMock()
    monkeypatch.setattr(Instruction, "wake_runs_waiting_for_provider", wake)
    with _build_client(tmp_path) as client:
        response = client.post(f"/api/providers/{provider}/key", json={"key": "sk-new"})
    assert response.status_code == 200, response.text
    wake.assert_awaited_once()


async def test_a_key_for_a_directory_provider_adds_it(tmp_path: Path, druks_db, monkeypatch):
    _stub_directory(monkeypatch, {"groq": [{"id": "groq/llama-4", "label": "Llama 4"}]})
    with _build_client(tmp_path) as client:
        response = client.post("/api/providers/groq/key", json={"key": "gsk-secret"})
        assert response.status_code == 200
        assert response.json()["provider"] == "groq"
        [catalog] = client.get("/api/providers/catalogs").json()
        assert (catalog["provider"], catalog["label"]) == ("groq", "Groq")
        assert client.post("/api/providers/nobody/key", json={"key": "x"}).status_code == 404

        assert client.delete("/api/providers/groq/key").status_code == 204
        assert client.get("/api/providers/catalogs").json() == []
    assert await VaultSecret.list_keys(druks_db) == []


async def test_a_directory_key_holds_a_value_for_each_setting(
    tmp_path: Path, druks_db, monkeypatch
):
    _stub_directory(monkeypatch, {"infomaniak": [{"id": "infomaniak/qwen3", "label": "Qwen3"}]})
    url = "/api/providers/infomaniak/key"
    with _build_client(tmp_path) as client:
        assert client.post(url, json={"key": "sk"}).status_code == 422
        for value in ("https://evil.example", "105/x?", "evil.example@105"):
            settings = {"INFOMANIAK_PRODUCT_ID": value}
            assert client.post(url, json={"key": "sk", "settings": settings}).status_code == 422
        response = client.post(
            url, json={"key": "sk", "settings": {"INFOMANIAK_PRODUCT_ID": " 105 ", "OTHER": "1"}}
        )
        assert response.status_code == 200
        assert response.json()["settings"] == {"INFOMANIAK_PRODUCT_ID": "105"}
    [key] = await VaultSecret.list_keys(druks_db)
    assert key.identity["settings"] == {"INFOMANIAK_PRODUCT_ID": "105"}


@pytest.mark.parametrize(("status", "saved"), [(401, False), (403, True), (404, True)])
async def test_a_directory_key_is_refused_only_when_the_provider_refuses_it(
    tmp_path: Path, druks_db, monkeypatch, status, saved
):
    async def fetch_catalogs():
        return {"infomaniak": [{"id": "infomaniak/qwen3", "label": "Qwen3"}]}

    requests = []

    async def handle_async_request(self, request):
        requests.append(request)
        return httpx.Response(status, request=request)

    monkeypatch.setattr(directory, "fetch_catalogs", fetch_catalogs)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    body = {"key": "wrong-key", "settings": {"INFOMANIAK_PRODUCT_ID": "105"}}
    with _build_client(tmp_path) as client:
        response = client.post("/api/providers/infomaniak/key", json=body)

    [request] = requests
    assert str(request.url) == "https://api.infomaniak.com/2/ai/105/openai/v1/models"
    assert request.headers["authorization"] == "Bearer wrong-key"
    assert (response.status_code == 200) is saved
    if not saved:
        assert response.json()["detail"] == (
            "Infomaniak refused the key (unauthorized). Check the key, and paste it again."
        )
    assert bool(await VaultSecret.list_keys(druks_db)) is saved


def test_directory_lists_the_providers_one_can_add(tmp_path: Path):
    with _build_client(tmp_path) as client:
        providers = {
            provider["provider"]: provider
            for provider in client.get("/api/providers/directory").json()
        }
    assert providers["groq"] == {
        "provider": "groq",
        "label": "Groq",
        "documentationUrl": "https://console.groq.com/docs/models",
        "apiUrl": "https://api.groq.com/openai/v1",
        "keyVariable": "GROQ_API_KEY",
        "settings": [],
    }
    assert not {"anthropic", "openai"} & set(providers)


def test_disconnect_without_a_login_is_a_no_op(tmp_path: Path):
    with _build_client(tmp_path) as client:
        response = client.delete("/api/providers/anthropic/connection")
    assert response.status_code == 204


def test_unknown_provider_is_404(tmp_path: Path):
    with _build_client(tmp_path) as client:
        assert client.delete("/api/providers/nope/connection").status_code == 404
        assert client.delete("/api/providers/nope/key").status_code == 404


async def test_catalogs_list_the_shared_lists_and_the_ones_of_the_requesting_accounts_logins(
    tmp_path: Path, druks_db
):
    await Account.get_or_create(druks_db, "op@example.com")
    await ProviderCatalog.create(
        druks_db,
        "anthropic",
        [{"id": "anthropic/claude-fable-5", "label": "Claude Fable 5", "efforts": []}],
        label="Anthropic",
    )
    login = {"claudeAiOauth": {"accessToken": "x"}}
    for email in ("member@example.com", "other@example.com"):
        await connect_provider(AnthropicProvider, login, provider_email=email)
    await ProviderCatalog.create(
        druks_db, "anthropic", [_OPUS], label="Anthropic", credential_type=LOGIN
    )
    # A list of a type of login that no reader has.
    await ProviderCatalog.create(
        druks_db, "anthropic", [], label="Anthropic", credential_type=SETUP_TOKEN
    )
    await druks_db.commit()
    with header_client(tmp_path) as client:
        catalogs = {
            email: client.get("/api/providers/catalogs", headers={IDENTITY_HEADER: email}).json()
            for email in ("op@example.com", "member@example.com", "other@example.com")
        }
        other = {IDENTITY_HEADER: "other@example.com"}
        client.delete("/api/providers/anthropic/connection", headers=other)
        disconnected = client.get("/api/providers/catalogs", headers=other).json()
    [shared] = catalogs["op@example.com"]
    assert shared["provider"] == "anthropic"
    assert shared["label"] == "Anthropic"
    assert shared["billing"] == "api_key"
    assert shared["models"] == [{"id": "anthropic/claude-fable-5", "label": "Claude Fable 5"}]
    assert shared["fetchedAt"]
    member_catalogs = catalogs["member@example.com"]
    assert [(catalog["billing"], catalog["models"]) for catalog in member_catalogs] == [
        ("api_key", shared["models"]),
        ("subscription", [_OPUS]),
    ]
    assert catalogs["other@example.com"] == member_catalogs
    assert disconnected == [shared]


async def test_an_account_with_no_login_sees_the_unattended_accounts_list_only_without_a_shared_one(
    tmp_path: Path, druks_db
):
    fable = {"id": "anthropic/claude-fable-5", "label": "Claude Fable 5"}
    token = {"accessToken": "sk-ant-oat01-x", "scopes": ["user:inference"]}
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "x"}})
    await connect_provider(
        AnthropicProvider, {"claudeAiOauth": token}, provider_email="token@example.com"
    )
    for credential_type, model in ((LOGIN, _OPUS), (SETUP_TOKEN, fable)):
        await ProviderCatalog.create(
            druks_db, "anthropic", [model], label="Anthropic", credential_type=credential_type
        )
    await druks_db.commit()

    def list_models(client, email):
        catalogs = client.get("/api/providers/catalogs", headers={IDENTITY_HEADER: email}).json()
        return [(catalog["billing"], catalog["models"]) for catalog in catalogs]

    with header_client(tmp_path) as client:
        assert list_models(client, "member@example.com") == [("subscription", [_OPUS])]
        assert list_models(client, "token@example.com") == [("subscription", [fable])]
        await ProviderCatalog.create(druks_db, "anthropic", [fable], label="Anthropic")
        await druks_db.commit()
        assert list_models(client, "member@example.com") == [("api_key", [fable])]


def _sign_in_with(monkeypatch, tmp_path: Path, method: str) -> None:
    settings = make_settings(tmp_path, providers={"anthropic": {"sign_in": method}})
    monkeypatch.setattr("druks.harnesses.providers.get_settings", lambda: settings)


async def test_a_pasted_setup_token_is_the_requesting_accounts_subscription(
    tmp_path: Path, druks_db, monkeypatch
):
    _sign_in_with(monkeypatch, tmp_path, "setup_token")
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    with _build_client(tmp_path) as client:
        response = client.post(
            "/api/providers/anthropic/sign-in/token", json={"token": " sk-ant-oat01-pasted \n"}
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["providerEmail"], body["connected"]) == (None, True)
    expires_at = datetime.fromisoformat(body["expiresAt"])
    assert timedelta(days=364) < expires_at - datetime.now(UTC) <= timedelta(days=365)

    account = await Account.get_or_create(druks_db, "op@example.com")
    row = await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), account.id
    )
    assert row.secrets["claudeAiOauth"]["accessToken"] == "sk-ant-oat01-pasted"
    assert row.secrets["claudeAiOauth"]["scopes"] == ["user:inference"]
    assert "refreshToken" not in row.secrets["claudeAiOauth"]
    assert row.identity == {"email": None}


def test_a_pasted_token_wakes_the_runs_waiting_out_a_quota(tmp_path: Path, monkeypatch):
    _sign_in_with(monkeypatch, tmp_path, "setup_token")
    wake = AsyncMock()
    monkeypatch.setattr(Instruction, "wake_runs_waiting_for_provider", wake)
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    with _build_client(tmp_path) as client:
        client.post("/api/providers/anthropic/sign-in/token", json={"token": "sk-ant-oat01-x"})
    wake.assert_awaited_once()


def test_a_token_of_another_shape_is_refused(tmp_path: Path, monkeypatch):
    _sign_in_with(monkeypatch, tmp_path, "setup_token")
    with _build_client(tmp_path) as client:
        response = client.post(
            "/api/providers/anthropic/sign-in/token", json={"token": "sk-ant-api03-key"}
        )
        openai = client.post(
            "/api/providers/openai/sign-in/token", json={"token": "sk-ant-oat01-x"}
        )
    assert response.status_code == 422
    assert response.json()["detail"].startswith("That is not a setup token.")
    assert openai.status_code == 422
    assert openai.json()["detail"] == "OpenAI does not sign in with a pasted token."


def test_the_installation_offers_one_sign_in_method(tmp_path: Path, monkeypatch):
    _sign_in_with(monkeypatch, tmp_path, "setup_token")
    with _build_client(tmp_path) as client:
        [anthropic, _] = client.get("/api/providers").json()
        start = client.post("/api/providers/anthropic/connection/start")
        complete = client.post(
            "/api/providers/anthropic/connection/complete",
            json={"code": "code", "connectionId": "flow"},
        )
    assert anthropic["signIn"] == "token"
    assert (start.status_code, complete.status_code) == (422, 422)
    assert start.json()["detail"].startswith(
        "This installation signs in with setup_token, not oauth."
    )

    _sign_in_with(monkeypatch, tmp_path, "oauth")
    with _build_client(tmp_path) as client:
        paste = client.post(
            "/api/providers/anthropic/sign-in/token", json={"token": "sk-ant-oat01-x"}
        )
    assert paste.status_code == 422
    assert paste.json()["detail"].startswith(
        "This installation signs in with oauth, not setup_token."
    )
