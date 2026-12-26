import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import connect_provider
from druks.accounts.models import Account
from druks.harnesses import providers as pbase
from druks.harnesses.config import check_config
from druks.harnesses.directory import (
    add_provider,
    list_providers,
    parse_catalogs,
    refresh_added_catalogs,
)
from druks.harnesses.exceptions import CatalogError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import configure_settings
from druks.testing import make_settings

_LLAMA = {"id": "groq/llama-4", "label": "Llama 4"}
_GROQ = {
    "name": "Groq",
    "npm": "@ai-sdk/groq",
    "env": ["GROQ_API_KEY"],
    "models": {"llama-4": {"name": "Llama 4", "tool_call": True}},
}


def _resp(status: int, body: object) -> httpx.Response:
    text = body if isinstance(body, str) else json.dumps(body)
    return httpx.Response(status, text=text, request=httpx.Request("GET", "https://x"))


def _mock_get(monkeypatch, response):
    calls = []

    async def fake_get(self, url, *, headers=None, **_kwargs):
        calls.append({"url": url, "headers": headers})
        return response

    monkeypatch.setattr(pbase.httpx.AsyncClient, "get", fake_get)
    return calls


def _claude_login(**kwargs):
    block = {
        "accessToken": "tok",
        "expiresAt": int((datetime.now(UTC) + timedelta(hours=2)).timestamp() * 1000),
    }
    return connect_provider(AnthropicProvider, {"claudeAiOauth": block}, **kwargs)


def test_anthropic_parse_namespaces_ids_and_keeps_labels() -> None:
    payload = json.dumps(
        {
            "data": [
                {"id": "claude-fable-5", "display_name": "Claude Fable 5", "type": "model"},
                {"id": "claude-opus-4-8"},
            ],
            "has_more": False,
        }
    )

    assert AnthropicProvider._parse_catalog(payload, billing="subscription") == (
        {"id": "anthropic/claude-fable-5", "label": "Claude Fable 5"},
        {"id": "anthropic/claude-opus-4-8", "label": "claude-opus-4-8"},
    )


@pytest.mark.parametrize(
    ("body", "tag"),
    [
        ('{"data": []}', "empty_list"),
        ('{"models": []}', "unexpected_payload"),
        ("<!doctype html>", "unparseable"),
    ],
)
def test_anthropic_parse_names_why_a_body_offers_nothing(body, tag) -> None:
    with pytest.raises(CatalogError) as error:
        AnthropicProvider._parse_catalog(body, billing="subscription")
    assert error.value.tag == tag


def test_codex_parse_keeps_only_listed_models() -> None:
    payload = json.dumps(
        {
            "models": [
                {
                    "slug": "gpt-5.6-sol",
                    "display_name": "GPT-5.6-Sol",
                    "visibility": "list",
                    "minimal_client_version": "0.144.0",
                    "supported_reasoning_levels": [{"effort": "low"}, {"effort": "xhigh"}],
                },
                {
                    "slug": "codex-auto-review",
                    "display_name": "Codex Auto Review",
                    "visibility": "hide",
                },
            ]
        }
    )

    assert OpenAiProvider._parse_catalog(payload, billing="subscription") == (
        {
            "id": "openai/gpt-5.6-sol",
            "label": "GPT-5.6-Sol",
            "efforts": ["low", "xhigh"],
            "minimal_client_version": "0.144.0",
        },
    )


def test_codex_parse_empty_catalog_is_an_error() -> None:
    """A stale-low ``client_version`` yields ``200 {"models": []}`` — that must
    never read as "no models" and wipe the stored list."""
    with pytest.raises(CatalogError, match="empty_list"):
        OpenAiProvider._parse_catalog(json.dumps({"models": []}), billing="subscription")


def test_openai_parse_keeps_the_chat_models_of_its_own_list() -> None:
    raw = json.dumps(
        {
            "data": [
                {"id": "gpt-5.5", "object": "model"},
                {"id": "o3-mini", "object": "model"},
                {"id": "gpt-4o-realtime-preview", "object": "model"},
                {"id": "whisper-1", "object": "model"},
                {"id": "text-embedding-3-small", "object": "model"},
            ]
        }
    )

    assert OpenAiProvider._parse_catalog(raw, billing="api_key") == (
        {"id": "openai/gpt-5.5", "label": "gpt-5.5"},
        {"id": "openai/o3-mini", "label": "o3-mini"},
    )
    with pytest.raises(CatalogError, match="unexpected_payload"):
        OpenAiProvider._parse_catalog(json.dumps({"models": []}), billing="api_key")
    with pytest.raises(CatalogError, match="empty_list"):
        OpenAiProvider._parse_catalog(
            json.dumps({"data": [{"id": "whisper-1"}]}), billing="api_key"
        )


def test_directory_reads_the_models_that_get_the_key_for_the_chosen_providers() -> None:
    catalogs = parse_catalogs(
        json.dumps(
            {
                "infomaniak": {
                    "npm": "@ai-sdk/openai-compatible",
                    "models": {
                        "qwen3": {"id": "different-model-id", "name": "Qwen3", "tool_call": True},
                        # A model that calls no tools.
                        "bge": {"name": "BGE", "tool_call": False},
                    },
                },
                "azure": {
                    "npm": "@ai-sdk/azure",
                    "models": {
                        "gpt-5.1": {"name": "GPT-5.1", "tool_call": True},
                        # A model with an SDK and a host of its own.
                        "claude-haiku-4-5": {
                            "tool_call": True,
                            "provider": {
                                "npm": "@ai-sdk/anthropic",
                                "api": "https://${AZURE_RESOURCE_NAME}.services.ai.azure.com/v1",
                            },
                        },
                    },
                },
                "fireworks-ai": {
                    "npm": "@ai-sdk/openai-compatible",
                    "models": {
                        "glm-5": {
                            "tool_call": True,
                            "provider": {"api": "https://api.fireworks.ai/inference/v1/"},
                        },
                        # A model on another host.
                        "glm-5-us": {
                            "tool_call": True,
                            "provider": {"api": "https://us.api.fireworks.ai/inference/v1/"},
                        },
                    },
                },
                # A provider that an admin cannot add, and one that has no model.
                "zenifra": {"models": {"m": {"tool_call": True}}},
                "groq": {"npm": "@ai-sdk/groq", "models": {}},
            }
        )
    )

    assert catalogs == {
        "azure": [{"id": "azure/gpt-5.1", "label": "GPT-5.1"}],
        "fireworks-ai": [{"id": "fireworks-ai/glm-5", "label": "glm-5"}],
        "infomaniak": [{"id": "infomaniak/qwen3", "label": "Qwen3"}],
    }
    with pytest.raises(CatalogError, match="unparseable"):
        parse_catalogs("<!doctype html>")
    with pytest.raises(CatalogError, match="empty_list"):
        parse_catalogs(json.dumps({"zenifra": {"models": {"m": {"tool_call": True}}}}))


async def test_anthropic_fetch_uses_the_oauth_token(monkeypatch, druks_db):
    subscription = await _claude_login()
    body = {"data": [{"id": "claude-fable-5", "display_name": "Claude Fable 5"}]}
    calls = _mock_get(monkeypatch, _resp(200, body))

    models = await AnthropicProvider.fetch_catalog(subscription)

    assert models == ({"id": "anthropic/claude-fable-5", "label": "Claude Fable 5"},)
    assert calls[0]["url"] == "https://api.anthropic.com/v1/models?limit=100"
    assert calls[0]["headers"]["Authorization"] == "Bearer tok"


async def test_anthropic_fetch_uses_the_api_key(monkeypatch):
    calls = _mock_get(monkeypatch, _resp(200, {"data": [{"id": "claude-fable-5"}]}))

    await AnthropicProvider.fetch_catalog(key="sk-ant")

    assert calls[0]["headers"]["x-api-key"] == "sk-ant"
    assert "Authorization" not in calls[0]["headers"]


async def test_codex_fetch_sends_the_account_header(monkeypatch, druks_db):
    tokens = {"access_token": "a.b.c", "account_id": "acc-7"}
    subscription = await connect_provider(OpenAiProvider, {"tokens": tokens})
    calls = _mock_get(monkeypatch, _resp(200, {"models": []}))

    with pytest.raises(CatalogError, match="empty_list"):
        await OpenAiProvider.fetch_catalog(subscription)
    toolchain = json.loads(
        (Path(pbase.__file__).parents[1] / "sandbox/toolchain/package.json").read_text()
    )
    assert calls[0]["url"] == (
        "https://chatgpt.com/backend-api/codex/models"
        f"?client_version={toolchain['dependencies']['@openai/codex']}"
    )
    assert calls[0]["headers"]["ChatGPT-Account-Id"] == "acc-7"


async def test_fetch_names_an_http_failure(monkeypatch, druks_db):
    subscription = await _claude_login()
    _mock_get(monkeypatch, _resp(503, "down"))

    with pytest.raises(CatalogError, match="http_503"):
        await AnthropicProvider.fetch_catalog(subscription)


async def test_refresh_stores_the_catalog_and_keeps_it_on_failure(monkeypatch, druks_db):
    await _claude_login()
    _mock_get(monkeypatch, _resp(200, {"data": [{"id": "claude-fable-5"}]}))
    await AnthropicProvider.refresh_catalog(druks_db)
    [stored] = await ProviderCatalog.list_all(druks_db)
    assert stored.provider == "anthropic"
    assert stored.models == [{"id": "anthropic/claude-fable-5", "label": "claude-fable-5"}]

    _mock_get(monkeypatch, _resp(200, {"data": []}))
    await AnthropicProvider.refresh_catalog(druks_db)
    [kept] = await ProviderCatalog.list_all(druks_db)
    assert kept.models == stored.models


async def test_refresh_without_a_login_stores_nothing(monkeypatch, druks_db):
    calls = _mock_get(monkeypatch, _resp(200, {"data": [{"id": "claude-fable-5"}]}))
    await AnthropicProvider.refresh_catalog(druks_db)
    assert calls == []
    assert await ProviderCatalog.list_all(druks_db) == []


async def test_openai_refresh_reads_its_own_list_over_the_key(monkeypatch, druks_db):
    account = await Account.get_or_create(druks_db, "op@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("openai"), "sk-openai", pasted_by=account)
    calls = _mock_get(monkeypatch, _resp(200, {"data": [{"id": "gpt-5.5"}, {"id": "whisper-1"}]}))
    await OpenAiProvider.refresh_catalog(druks_db)
    assert calls[0]["url"] == "https://api.openai.com/v1/models"
    assert calls[0]["headers"] == {"Authorization": "Bearer sk-openai"}
    [stored] = await ProviderCatalog.list_all(druks_db)
    assert stored.label == "OpenAI"
    assert stored.models == [{"id": "openai/gpt-5.5", "label": "gpt-5.5"}]

    # A subscription's endpoint wins once one exists.
    await connect_provider(
        OpenAiProvider,
        {"tokens": {"access_token": "a.b.c", "account_id": "acc-7"}},
        provider_email="seat@example.com",
    )
    calls = _mock_get(
        monkeypatch,
        _resp(200, {"models": [{"slug": "gpt-5.6", "visibility": "list"}]}),
    )
    await OpenAiProvider.refresh_catalog(druks_db)
    assert calls[0]["url"].startswith("https://chatgpt.com/backend-api/codex/models")
    [stored] = await ProviderCatalog.list_all(druks_db)
    assert [model["id"] for model in stored.models] == ["openai/gpt-5.6"]


async def test_openai_refresh_stores_what_each_model_costs(monkeypatch, druks_db):
    account = await Account.get_or_create(druks_db, "op@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("openai"), "sk-openai", pasted_by=account)
    price = {"input": 8, "output": 40, "cache_read": 0.4}
    # A subagent can run a model that is not in OpenAI's own list.
    models = {"gpt-6": {"cost": price}, "gpt-6-mini": {"cost": price}, "gpt-free": {}}
    body = {"data": [{"id": "gpt-6"}], "openai": {"models": models}}
    calls = _mock_get(monkeypatch, _resp(200, body))

    await OpenAiProvider.refresh_catalog(druks_db)

    assert [call["url"] for call in calls] == [
        "https://api.openai.com/v1/models",
        "https://models.dev/api.json",
    ]
    prices = {"gpt-6": price, "gpt-6-mini": price}
    assert await ProviderCatalog.get_prices(druks_db, "openai") == prices

    _mock_get(monkeypatch, _resp(503, "down"))
    await OpenAiProvider.refresh_catalog(druks_db)
    assert await ProviderCatalog.get_prices(druks_db, "openai") == prices


def test_directory_lists_each_provider_with_the_settings_that_its_url_names():
    providers = {provider["provider"]: provider for provider in list_providers()}

    assert len(providers) == 22
    assert providers["azure"] == {
        "provider": "azure",
        "label": "Azure OpenAI",
        "documentation_url": (
            "https://learn.microsoft.com/en-us/azure/ai-services/openai/concepts/models"
        ),
        "api_url": "https://${AZURE_RESOURCE_NAME}.openai.azure.com/openai/v1",
        "key_variable": "AZURE_API_KEY",
        "settings": ["AZURE_RESOURCE_NAME"],
    }
    assert providers["groq"]["settings"] == []


async def test_adding_a_directory_provider_creates_its_catalog(monkeypatch, druks_db):
    calls = _mock_get(monkeypatch, _resp(200, {"groq": _GROQ}))

    assert (await add_provider(druks_db, "groq"))["key_variable"] == "GROQ_API_KEY"
    assert [call["url"] for call in calls] == ["https://models.dev/api.json"]
    [stored] = await ProviderCatalog.list_all(druks_db)
    assert (stored.provider, stored.label, stored.models) == ("groq", "Groq", [_LLAMA])
    with pytest.raises(KeyError):
        await add_provider(druks_db, "nobody")
    # Models.dev gives this provider no model.
    with pytest.raises(CatalogError, match="empty_list"):
        await add_provider(druks_db, "mistral")
    _mock_get(monkeypatch, _resp(503, "down"))
    with pytest.raises(CatalogError, match="http_503"):
        await add_provider(druks_db, "groq")


async def test_added_catalogs_refresh_from_the_directory(monkeypatch, druks_db):
    account = await Account.get_or_create(druks_db, "op@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("groq"), "gsk", pasted_by=account)
    await VaultSecret.paste(druks_db, Audience.provider("anthropic"), "sk-ant", pasted_by=account)
    calls = _mock_get(monkeypatch, _resp(200, {"groq": _GROQ}))

    await refresh_added_catalogs(druks_db)

    # Only the added provider reads the directory; anthropic is registered.
    assert [call["url"] for call in calls] == ["https://models.dev/api.json"]
    [stored] = await ProviderCatalog.list_all(druks_db)
    assert (stored.provider, stored.label) == ("groq", "Groq")


async def test_the_refresh_keeps_the_model_that_druks_toml_configures(
    tmp_path, monkeypatch, druks_db
):
    providers = {"groq": {"model": "llama-5", "api_key": "gsk"}}
    configure_settings(make_settings(tmp_path, providers=providers))
    await VaultSecret.store(
        druks_db,
        SecretKind.STATIC,
        Audience.provider("groq"),
        secrets={"value": "gsk"},
        identity={"settings": {}, "managed": True},
    )
    _mock_get(monkeypatch, _resp(200, {"groq": _GROQ}))

    await refresh_added_catalogs(druks_db)

    catalog = await druks_db.get(ProviderCatalog, "groq")
    assert catalog.models == [_LLAMA, {"id": "groq/llama-5", "label": "llama-5"}]
    await check_config(druks_db, "opencode", "groq/llama-5", "api_key")
