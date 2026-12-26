import logging
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from druks.accounts.models import Account
from druks.harnesses import connections, directory
from druks.harnesses.config import check_config, has_credential
from druks.harnesses.connections import connect_key
from druks.harnesses.exceptions import CatalogError, ProviderEntryError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import AnthropicProvider, get_provider, provider_label
from druks.models import Base
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import Settings, configure_settings
from druks.testing import make_settings
from druks.user_settings.models import InstallationSettings

_MODEL = "openrouter/anthropic/claude-sonnet-5.6"
_SONNET = {"id": _MODEL, "label": "Claude Sonnet 5.6"}
_GPT = {"id": "openrouter/openai/gpt-5.5", "label": "GPT-5.5"}
_LLAMA = {"id": "groq/llama-4", "label": "Llama 4"}


@pytest.fixture
def models_dev(monkeypatch):
    """The model lists of Models.dev, as ``fetch_catalogs`` reads them."""
    fetch = AsyncMock(return_value={"openrouter": [_SONNET], "groq": [_LLAMA]})
    monkeypatch.setattr(directory, "fetch_catalogs", fetch)
    return fetch


def _configure(tmp_path: Path, providers: dict) -> None:
    configure_settings(make_settings(tmp_path, providers=providers))


def _openrouter(model: str = "anthropic/claude-sonnet-5.6", key: str = "sk-or-file") -> dict:
    return {"openrouter": {"model": model, "api_key": key}}


async def _get_defaults(session) -> tuple[str, str, str]:
    settings = await InstallationSettings.get_or_create(session)
    return settings.default_harness, settings.default_model, settings.default_billing


async def test_a_start_installs_the_key_and_the_provider_and_runs_the_defaults_on_them(
    tmp_path, druks_db, models_dev
):
    _configure(tmp_path, _openrouter())

    await connections.sync_configuration(druks_db)

    [key] = await VaultSecret.list_keys(druks_db)
    assert (key.kind, key.audience, key.account_id) == (
        SecretKind.STATIC,
        Audience.provider("openrouter"),
        None,
    )
    assert key.secrets == {"value": "sk-or-file"}
    assert key.identity == {"settings": {}, "managed": True}
    catalog = await ProviderCatalog.lookup(druks_db, "openrouter")
    assert (catalog.label, catalog.models) == ("OpenRouter", [_SONNET])
    assert await _get_defaults(druks_db) == ("opencode", _MODEL, "api_key")


async def test_a_start_with_the_same_files_changes_nothing(
    tmp_path, druks_db, models_dev, monkeypatch
):
    _configure(tmp_path, _openrouter())
    await connections.sync_configuration(druks_db)
    [key] = await VaultSecret.list_keys(druks_db)
    catalog = await ProviderCatalog.lookup(druks_db, "openrouter")
    installed = (key.secrets, key.updated_at, catalog.models, catalog.fetched_at)
    models_dev.reset_mock()
    # The clock reads whole seconds, so a write in the next start shows only an hour later.
    later = Base.utc_now() + timedelta(hours=1)
    monkeypatch.setattr(Base, "utc_now", staticmethod(lambda: later))

    await connections.sync_configuration(druks_db)

    await druks_db.refresh(key)
    await druks_db.refresh(catalog)
    assert (key.secrets, key.updated_at, catalog.models, catalog.fetched_at) == installed
    models_dev.assert_not_awaited()
    assert await _get_defaults(druks_db) == ("opencode", _MODEL, "api_key")


async def test_a_new_key_in_the_file_replaces_the_stored_key(tmp_path, druks_db, models_dev):
    _configure(tmp_path, _openrouter())
    await connections.sync_configuration(druks_db)
    _configure(tmp_path, _openrouter(key="sk-or-rotated"))

    await connections.sync_configuration(druks_db)

    [key] = await VaultSecret.list_keys(druks_db)
    assert key.secrets == {"value": "sk-or-rotated"}


async def test_a_model_that_the_list_lacks_reads_the_list_again(tmp_path, druks_db, models_dev):
    _configure(tmp_path, _openrouter())
    await connections.sync_configuration(druks_db)
    models_dev.reset_mock()
    models_dev.return_value = {"openrouter": [_SONNET, _GPT]}
    _configure(tmp_path, _openrouter(model="openai/gpt-5.5"))

    await connections.sync_configuration(druks_db)

    models_dev.assert_awaited_once()
    catalog = await ProviderCatalog.lookup(druks_db, "openrouter")
    assert catalog.models == [_SONNET, _GPT]


async def test_a_new_model_keeps_the_unlisted_model_of_the_defaults(tmp_path, druks_db, models_dev):
    _configure(tmp_path, _openrouter(model="vendor/unlisted"))
    await connections.sync_configuration(druks_db)
    models_dev.return_value = {"openrouter": [_SONNET, _GPT]}
    _configure(tmp_path, _openrouter(model="openai/gpt-5.5"))

    await connections.sync_configuration(druks_db)

    defaults = await _get_defaults(druks_db)
    assert defaults == ("opencode", "openrouter/vendor/unlisted", "api_key")
    await check_config(druks_db, *defaults)


async def test_the_key_of_the_file_replaces_a_pasted_key(tmp_path, druks_db, models_dev):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    pasted = await VaultSecret.paste(
        druks_db, Audience.provider("openrouter"), "sk-or-pasted", pasted_by=admin
    )
    _configure(tmp_path, _openrouter())

    await connections.sync_configuration(druks_db)

    [key] = await VaultSecret.list_keys(druks_db)
    assert key.id == pasted.id
    assert key.secrets == {"value": "sk-or-file"}
    assert key.identity == {"settings": {}, "managed": True}


async def test_defaults_that_run_on_a_credential_stay(tmp_path, druks_db, models_dev):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    await VaultSecret.store(
        druks_db,
        SecretKind.SUBSCRIPTION,
        Audience.provider("anthropic"),
        account_id=admin.id,
        secrets={"claudeAiOauth": {"accessToken": "x"}},
        identity={"email": "admin@example.com"},
    )
    defaults = await _get_defaults(druks_db)
    _configure(tmp_path, _openrouter())

    await connections.sync_configuration(druks_db)

    assert [key.audience_name for key in await VaultSecret.list_keys(druks_db)] == ["openrouter"]
    assert await ProviderCatalog.lookup(druks_db, "openrouter")
    assert await _get_defaults(druks_db) == defaults


async def test_a_removed_entry_takes_its_key_and_its_provider_with_it(
    tmp_path, druks_db, models_dev, monkeypatch
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("groq"), "gsk-pasted", pasted_by=admin)
    await ProviderCatalog.create(druks_db, "groq", [_LLAMA], label="Groq")
    _configure(tmp_path, _openrouter())
    await connections.sync_configuration(druks_db)
    _configure(tmp_path, {})

    await connections.sync_configuration(druks_db)

    assert [key.audience_name for key in await VaultSecret.list_keys(druks_db)] == ["groq"]
    catalogs = await ProviderCatalog.list_all(druks_db, admin)
    assert [catalog.provider for catalog in catalogs] == ["groq"]
    assert not await has_credential(druks_db, _MODEL, "api_key")
    assert await provider_label(druks_db, "openrouter") == "openrouter"
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())

    await connect_key(druks_db, get_provider("anthropic"), admin, "sk-ant")

    assert await _get_defaults(druks_db) == ("claude", "anthropic/claude-opus-4-7", "api_key")


async def test_a_start_that_cannot_read_models_dev_keeps_the_configured_model(
    tmp_path, druks_db, models_dev, caplog
):
    models_dev.side_effect = CatalogError("network")
    _configure(tmp_path, _openrouter(key="sk-or-sentinel"))

    with caplog.at_level(logging.WARNING, logger=directory.__name__):
        await connections.sync_configuration(druks_db)

    catalog = await ProviderCatalog.lookup(druks_db, "openrouter")
    assert catalog.models == [{"id": _MODEL, "label": "anthropic/claude-sonnet-5.6"}]
    await check_config(druks_db, "opencode", _MODEL, "api_key")
    assert "network" in caplog.text
    assert "sk-or-sentinel" not in caplog.text


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    path = tmp_path / "druks.toml"
    path.write_text("")
    monkeypatch.setenv("DRUKS_CONFIG", str(path))
    return path


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    path = tmp_path / "secrets"
    path.mkdir()
    monkeypatch.setenv("DRUKS_SECRETS_DIR", str(path))
    return path


async def test_each_entry_installs_and_the_first_in_druks_toml_runs_the_defaults(
    configuration, secrets, druks_db, models_dev
):
    configuration.write_text(
        '[providers.openrouter]\nmodel = "anthropic/claude-sonnet-5.6"\n\n'
        '[providers.groq]\nmodel = "llama-4"\n'
    )
    (secrets / "providers.openrouter.api_key").write_text("sk-or-file")
    (secrets / "providers.groq.api_key").write_text("gsk-file")
    configure_settings(Settings())

    await connections.sync_configuration(druks_db)

    keys = await VaultSecret.list_keys(druks_db)
    assert {key.audience_name: key.secrets["value"] for key in keys} == {
        "groq": "gsk-file",
        "openrouter": "sk-or-file",
    }
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    catalogs = await ProviderCatalog.list_all(druks_db, admin)
    assert [catalog.provider for catalog in catalogs] == ["groq", "openrouter"]
    assert await _get_defaults(druks_db) == ("opencode", _MODEL, "api_key")


@pytest.mark.parametrize(
    ("body", "files", "message"),
    [
        (
            '[providers.openrouter]\nmodel = "x"',
            [],
            "providers.openrouter.api_key\n  Field required",
        ),
        ("", ["providers.groq.api_key"], "providers.groq.model\n  Field required"),
        (
            '[providers.nobody]\nmodel = "x"',
            ["providers.nobody.api_key"],
            "these providers: nobody.",
        ),
        (
            '[providers.azure]\nmodel = "gpt-5"',
            ["providers.azure.api_key"],
            "these providers: azure.",
        ),
        (
            '[providers.anthropic]\nmodel = "claude"',
            [],
            "providers.anthropic.model\n  Extra inputs",
        ),
        ("", ["providers.openai.api_key"], "providers.openai.model\n  Field required"),
        ("", ["providers.groq.token"], "providers.groq.token\n  Extra inputs"),
        (
            '[providers.groq]\nmodel = "llama-4"\napi_key = "sk-sentinel"',
            [],
            "Write the file providers.groq.api_key in DRUKS_SECRETS_DIR",
        ),
    ],
    ids=[
        "model_without_key",
        "key_without_model",
        "unknown_provider",
        "provider_with_settings",
        "anthropic_model",
        "openai_key",
        "unknown_field",
        "key_in_druks_toml",
    ],
)
async def test_an_invalid_entry_stops_the_start_and_names_it(
    configuration, secrets, druks_db, models_dev, body, files, message
):
    configuration.write_text(body)
    for name in files:
        (secrets / name).write_text("sk-sentinel")

    with pytest.raises((ValueError, ProviderEntryError)) as error:
        configure_settings(Settings())
        await connections.sync_configuration(druks_db)

    assert message in str(error.value)
    assert "sk-sentinel" not in str(error.value)
    assert await VaultSecret.list_keys(druks_db) == []
