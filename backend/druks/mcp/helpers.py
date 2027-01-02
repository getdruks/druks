from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from druks.mcp.constants import TOKEN_ENV_PREFIX, TOKEN_ENV_SUFFIX
from druks.mcp.enums import IdentityMode
from druks.mcp.exceptions import UnresolvedGrantAccountError

if TYPE_CHECKING:
    from druks.catalog import Catalog
    from druks.catalog.records import ServiceRecord


def get_bearer_token_env_var(name: str) -> str:
    return f"{TOKEN_ENV_PREFIX}{name.upper()}{TOKEN_ENV_SUFFIX}"


def get_host_service(url: str, catalog: "Catalog") -> "ServiceRecord | None":
    """The service that owns the host of the server at ``url``."""
    host = urlsplit(url).hostname
    return next((service for service in catalog.list_services() if service.mcp_host == host), None)


def get_grant_account(identity_mode: str | None, run_account_id: str | None) -> str | None:
    # Whose grant serves this caller: a shared server's grant lives under
    # installation scope whoever asks; a per-user server's under the asker.
    if identity_mode == IdentityMode.PER_USER and run_account_id:
        return run_account_id
    if identity_mode == IdentityMode.PER_USER:
        raise UnresolvedGrantAccountError(identity_mode, run_account_id)
    if identity_mode == IdentityMode.SHARED:
        return None
    raise UnresolvedGrantAccountError(identity_mode, run_account_id)
