from dataclasses import dataclass

from druks.mcp.constants import OAUTH_CALLBACK_PATH
from druks.mcp.enums import Credential
from druks.secrets.models import VaultSecret
from druks.settings import get_settings


@dataclass(frozen=True)
class McpServerAccess:
    """One MCP server as one account reaches it."""

    name: str
    url: str
    is_oauth: bool
    is_enabled: bool
    # A catalog definition, which Druks manages: disable it, never remove it.
    builtin: bool
    identity_mode: str | None
    # The scopes a connect requests. None requests what the server advertises.
    scopes: list[str] | None
    headers: dict
    secret_headers: dict[str, VaultSecret]
    # The service that owns the server's host.
    service: str | None
    uses_service_sign_in: bool
    credential: Credential
    # The account's grant, its sign-in at the service, or the service's login.
    # None for a header server, and for an account that has not connected.
    secret: VaultSecret | None
    # The live sign-in, or else the one that ended last.
    connection: VaultSecret | None
    # The OAuth client that an admin set for the server. None when Connect registers one.
    client_id: str | None

    @property
    def key_header(self) -> str | None:
        return next(iter(self.secret_headers), None)

    @property
    def has_token(self) -> bool:
        """Whether nothing blocks the server's auth at delivery."""
        if self.credential == Credential.HEADERS:
            return bool(self.secret_headers)
        return bool(self.secret)

    @property
    def supports_scope_selection(self) -> bool:
        """Whether Druks runs the server's OAuth flow itself, and so can choose its scopes."""
        return self.is_oauth and not self.uses_service_sign_in

    @property
    def redirect_uri(self) -> str | None:
        """Where the provider sends the browser back after consent, which an admin
        registers with a client. None when Druks runs no OAuth flow for the server, or has
        no urls.endpoint."""
        endpoint = get_settings().urls.endpoint
        if self.supports_scope_selection and endpoint:
            return f"{endpoint.rstrip('/')}{OAUTH_CALLBACK_PATH}"
