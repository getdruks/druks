import json
import logging
import re
from urllib.parse import urlsplit

import httpx
from drukbox_sdk import Secret
from sqlalchemy.ext.asyncio import AsyncSession

from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.user_settings.models import InstallationSettings

from . import exceptions
from .constants import MODELS_DEV_URL
from .models import ProviderCatalog
from .providers import is_registered, read_catalog

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 20.0
_BEARER = ("Authorization", "Bearer ")
# The providers that an admin can add, by Models.dev ID. Each has the API URL that its SDK
# calls and the variable that holds the key. ``auth`` is the header and the prefix that the
# SDK sends the key in, a bearer token when the provider names none. The secrets proxy
# writes the key there, on the host of the URL only. A ``${NAME}`` in the URL is a setting.
# The Azure entry runs no Claude model: those use another host.
_PROVIDERS: dict[str, dict] = {
    "amazon-bedrock": {
        "label": "Amazon Bedrock",
        "documentation_url": "https://docs.aws.amazon.com/bedrock/latest/userguide/models-supported.html",
        "api_url": "https://bedrock-runtime.${AWS_REGION}.amazonaws.com",
        "key_variable": "AWS_BEARER_TOKEN_BEDROCK",
    },
    "azure": {
        "label": "Azure OpenAI",
        "documentation_url": "https://learn.microsoft.com/en-us/azure/ai-services/openai/concepts/models",
        "api_url": "https://${AZURE_RESOURCE_NAME}.openai.azure.com/openai/v1",
        "key_variable": "AZURE_API_KEY",
        "auth": ("api-key", ""),
    },
    "cloudflare-workers-ai": {
        "label": "Cloudflare Workers AI",
        "documentation_url": "https://developers.cloudflare.com/workers-ai/models/",
        "api_url": "https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/ai/v1",
        "key_variable": "CLOUDFLARE_API_KEY",
    },
    "deepseek": {
        "label": "DeepSeek",
        "documentation_url": "https://api-docs.deepseek.com/quick_start/pricing",
        "api_url": "https://api.deepseek.com",
        "key_variable": "DEEPSEEK_API_KEY",
    },
    "fireworks-ai": {
        "label": "Fireworks AI",
        "documentation_url": "https://fireworks.ai/docs/",
        "api_url": "https://api.fireworks.ai/inference/v1",
        "key_variable": "FIREWORKS_API_KEY",
    },
    "google": {
        "label": "Google",
        "documentation_url": "https://ai.google.dev/gemini-api/docs/models",
        "api_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_variable": "GOOGLE_GENERATIVE_AI_API_KEY",
        "auth": ("x-goog-api-key", ""),
    },
    "groq": {
        "label": "Groq",
        "documentation_url": "https://console.groq.com/docs/models",
        "api_url": "https://api.groq.com/openai/v1",
        "key_variable": "GROQ_API_KEY",
    },
    "hetzner": {
        "label": "Hetzner",
        "documentation_url": "https://docs.hetzner.com/ai/inference-api/overview",
        "api_url": "https://inference.hetzner.com/v1",
        "key_variable": "HETZNER_API_KEY",
    },
    "huggingface": {
        "label": "Hugging Face",
        "documentation_url": "https://huggingface.co/docs/inference-providers",
        "api_url": "https://router.huggingface.co/v1",
        "key_variable": "HF_TOKEN",
    },
    "infomaniak": {
        "label": "Infomaniak",
        "documentation_url": "https://www.infomaniak.com/en/hosting/ai-services/open-source-models",
        "api_url": "https://api.infomaniak.com/2/ai/${INFOMANIAK_PRODUCT_ID}/openai/v1",
        "key_variable": "INFOMANIAK_API_KEY",
    },
    "minimax": {
        "label": "MiniMax",
        "documentation_url": "https://platform.minimax.io/docs/guides/quickstart",
        "api_url": "https://api.minimax.io/anthropic/v1",
        "key_variable": "MINIMAX_API_KEY",
        "auth": ("x-api-key", ""),
    },
    "mistral": {
        "label": "Mistral",
        "documentation_url": "https://docs.mistral.ai/getting-started/models/",
        "api_url": "https://api.mistral.ai/v1",
        "key_variable": "MISTRAL_API_KEY",
    },
    "moonshotai": {
        "label": "Moonshot AI",
        "documentation_url": "https://platform.kimi.ai/docs/api/chat",
        "api_url": "https://api.moonshot.ai/v1",
        "key_variable": "MOONSHOT_API_KEY",
    },
    "nebius": {
        "label": "Nebius Token Factory",
        "documentation_url": "https://docs.tokenfactory.nebius.com/",
        "api_url": "https://api.tokenfactory.nebius.com/v1",
        "key_variable": "NEBIUS_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter",
        "documentation_url": "https://openrouter.ai/models",
        "api_url": "https://openrouter.ai/api/v1",
        "key_variable": "OPENROUTER_API_KEY",
    },
    "ovhcloud": {
        "label": "OVHcloud AI Endpoints",
        "documentation_url": "https://www.ovhcloud.com/en/public-cloud/ai-endpoints/catalog/",
        "api_url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        "key_variable": "OVHCLOUD_API_KEY",
    },
    "scaleway": {
        "label": "Scaleway",
        "documentation_url": "https://www.scaleway.com/en/docs/generative-apis/",
        "api_url": "https://api.scaleway.ai/v1",
        "key_variable": "SCALEWAY_API_KEY",
    },
    "stackit": {
        "label": "STACKIT",
        "documentation_url": "https://docs.stackit.cloud/products/data-and-ai/ai-model-serving/basics/available-shared-models",
        "api_url": "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
        "key_variable": "STACKIT_API_KEY",
    },
    "togetherai": {
        "label": "Together AI",
        "documentation_url": "https://docs.together.ai/docs/serverless-models",
        "api_url": "https://api.together.xyz/v1",
        "key_variable": "TOGETHER_API_KEY",
    },
    "vercel": {
        "label": "Vercel AI Gateway",
        "documentation_url": "https://vercel.com/docs/ai-gateway",
        "api_url": "https://ai-gateway.vercel.sh/v4/ai",
        "key_variable": "AI_GATEWAY_API_KEY",
    },
    "xai": {
        "label": "SpaceXSI",
        "documentation_url": "https://docs.x.ai/docs/models",
        "api_url": "https://api.x.ai/v1",
        "key_variable": "XAI_API_KEY",
    },
    "zai": {
        "label": "Z.AI",
        "documentation_url": "https://docs.z.ai/guides/overview/pricing",
        "api_url": "https://api.z.ai/api/paas/v4",
        "key_variable": "ZHIPU_API_KEY",
    },
}
_SETTING = re.compile(r"\$\{(\w+)\}")
# A setting is a part of the host or of the path of the API URL. A `/`, a `:` or an `@`
# in its value moves the key to another host.
SETTING_VALUE = re.compile(r"[A-Za-z0-9._-]+")


def list_providers() -> list[dict]:
    """The providers that an admin can add by key."""
    return [
        {
            "provider": provider_id,
            "label": provider["label"],
            "documentation_url": provider["documentation_url"],
            "api_url": provider["api_url"],
            "key_variable": provider["key_variable"],
            "settings": _SETTING.findall(provider["api_url"]),
        }
        for provider_id, provider in _PROVIDERS.items()
    ]


async def fetch_catalogs() -> dict[str, list[dict]]:
    """Read from Models.dev the models of each provider that an admin can add."""
    return parse_catalogs(await read_catalog(MODELS_DEV_URL, {}))


def parse_catalogs(raw: str) -> dict[str, list[dict]]:
    """The models that Models.dev gives each provider that an admin can add. A model that
    calls no tools runs no agent. A model with an SDK or a host of its own takes the key in a
    place where the proxy does not write it. Neither is in the result."""
    try:
        listed = json.loads(raw)
        catalogs = {}
        for provider_id, row in _PROVIDERS.items():
            provider = listed.get(provider_id) or {}
            models = [
                {"id": f"{provider_id}/{model_id}", "label": model.get("name") or model_id}
                for model_id, model in provider.get("models", {}).items()
                if model.get("tool_call") and _has_key(provider, model, row["api_url"])
            ]
            if models:
                catalogs[provider_id] = sorted(models, key=lambda model: model["label"])
    except json.JSONDecodeError as exc:
        raise exceptions.CatalogError("unparseable") from exc
    except (AttributeError, TypeError) as exc:
        raise exceptions.CatalogError("unexpected_payload") from exc
    if catalogs:
        return catalogs
    raise exceptions.CatalogError("empty_list")


def _has_key(provider: dict, model: dict, api_url: str) -> bool:
    """Whether OpenCode sends this model's requests to the host of ``api_url`` with the SDK
    of its provider."""
    own = model.get("provider") or {}
    if "npm" in own and own["npm"] != provider.get("npm"):
        return False
    return "api" not in own or urlsplit(own["api"]).hostname == urlsplit(api_url).hostname


async def add_provider(session: AsyncSession, provider_id: str) -> dict:
    """Make a provider one of the installation's, with its models from Models.dev, and
    return its entry. A provider that an admin cannot add raises ``KeyError``."""
    for provider in list_providers():
        if provider["provider"] == provider_id:
            models = (await fetch_catalogs()).get(provider_id)
            if not models:
                raise exceptions.CatalogError("empty_list")
            await ProviderCatalog.create(session, provider_id, models, label=provider["label"])
            return provider
    raise KeyError(provider_id)


def get_api_url(provider_id: str, settings: dict[str, str]) -> str:
    """The API URL of a directory provider, with the values of its settings."""
    api_url = _PROVIDERS[provider_id]["api_url"]
    for name, value in settings.items():
        api_url = api_url.replace(f"${{{name}}}", value)
    return api_url


async def check_key(provider_id: str, key: str, settings: dict[str, str]) -> None:
    """Ask the provider for its model list with ``key``. Raises :class:`KeyCheckError` when
    the provider answers 401. Any other answer passes: a provider with no model list at its
    API URL, or a key that can only call a model, can answer 403."""
    provider = _PROVIDERS[provider_id]
    auth_header, auth_prefix = provider.get("auth", _BEARER)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            response = await client.get(
                f"{get_api_url(provider_id, settings)}/models",
                headers={auth_header: f"{auth_prefix}{key}"},
            )
    except httpx.HTTPError:
        logger.warning("Could not check the key of %s", provider_id, exc_info=True)
        return
    if response.status_code == 401:
        raise exceptions.KeyCheckError(
            f"{provider['label']} refused the key (unauthorized). Check the key, and paste it "
            "again."
        )


def get_secret(key: VaultSecret) -> Secret:
    """The Drukbox entry for the key of a directory provider. The proxy writes the key on the
    host of the URL that the key's settings make, in the header of the provider's SDK."""
    provider = _PROVIDERS[key.audience_name]
    api_url = get_api_url(key.audience_name, key.identity["settings"])
    auth_header, auth_prefix = provider.get("auth", _BEARER)
    return Secret(
        key.secrets["value"],
        host=urlsplit(api_url).hostname,
        auth_variable=provider["key_variable"],
        auth_header=auth_header,
        auth_prefix=auth_prefix,
    )


async def refresh_added_catalogs(session: AsyncSession) -> None:
    """Re-read Models.dev for every provider the operator added by key."""
    keys = await VaultSecret.list_keys(session)
    added = {row.audience_name for row in keys if not is_registered(row.audience_name)}
    if not added:
        return
    try:
        catalogs = await fetch_catalogs()
    except exceptions.CatalogError as exc:
        logger.warning("directory refresh failed: %s", exc)
        return
    for provider_id in added & catalogs.keys():
        await save_models(session, provider_id, catalogs[provider_id])


async def add_configured_model(session: AsyncSession, provider_id: str, model_id: str) -> None:
    """Put the model that druks.toml names in the provider's list. A list that lacks it is
    read again from Models.dev."""
    catalog = await ProviderCatalog.lookup(session, provider_id)
    models = catalog.models if catalog else []
    if model_id not in {model["id"] for model in models}:
        try:
            models = (await fetch_catalogs()).get(provider_id, models)
        except exceptions.CatalogError as error:
            # A start does not depend on Models.dev. The daily refresh reads the full list.
            logger.warning("Druks could not read the models of %s: %s", provider_id, error)
        await save_models(session, provider_id, models)


async def save_models(session: AsyncSession, provider_id: str, models: list[dict]) -> None:
    """Save the provider's model list. A model that the list lacks runs no agent, and
    Models.dev can lack a model that a configured provider runs, so the list keeps it."""
    used_ids = []
    if entry := get_settings().providers.configured.get(provider_id):
        settings = await InstallationSettings.get_or_create(session)
        used_ids = [f"{provider_id}/{entry.model}", settings.default_model]
    prefix = f"{provider_id}/"
    used_models = [
        {"id": model_id, "label": model_id.removeprefix(prefix)}
        for model_id in used_ids
        if model_id.startswith(prefix)
    ]
    models_by_id = {model["id"]: model for model in [*used_models, *models]}
    await ProviderCatalog.create(
        session,
        provider_id,
        sorted(models_by_id.values(), key=lambda model: model["label"]),
        label=_PROVIDERS[provider_id]["label"],
    )
