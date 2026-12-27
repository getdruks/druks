from typing import Annotated, Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field, StringConstraints

from druks.mcp.enums import Credential
from druks.schemas import Schema
from druks.secrets.schemas import ConnectionResponse

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class McpServerResponse(Schema):
    # A pure projection of one ``McpServerAccess``. Its ``secret`` is a vault
    # row, not a field here, so no secret serializes.
    model_config = ConfigDict(from_attributes=True)

    name: str
    url: str
    is_enabled: bool
    is_oauth: bool
    identity_mode: str | None
    # The scopes a connect requests. Null requests what the server advertises.
    scopes: list[str] | None
    builtin: bool
    # Whether the server can authenticate at delivery — never the token itself.
    has_token: bool
    # The live sign-in, or else the one that ended last.
    connection: ConnectionResponse | None
    key_header: str | None
    # Where the account's credential for the server comes from.
    credential: Credential
    # The service that owns the server's host.
    service: str | None
    # People sign in at that service, not at the server.
    uses_service_sign_in: bool
    # The OAuth client that an admin set. Null when Connect registers one.
    client_id: str | None
    # The redirect URI to register with a client at the provider.
    redirect_uri: str | None


class McpServerConnectionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    # Null identifies the shared connection every account uses.
    account_username: str | None = Field(
        default=None, validation_alias=AliasPath("account", "username")
    )


class McpServerScopesResponse(Schema):
    # What the server advertises, and what a connect requests. Null requests
    # the advertised list.
    advertised: list[str]
    requested: list[str] | None


class ConnectMcpServerResponse(Schema):
    # The consent URL the operator's browser opens; the grant lands via the
    # callback, never through this response.
    authorization_url: str


class McpServerDirectoryResponse(Schema):
    name: str
    title: str
    description: str
    url: str
    uses_service_sign_in: bool


class Person(BaseModel):
    """The identity endpoint's answer for a person who signs in at ``/mcp``."""

    id: NonBlank
    name: NonBlank


class CreateMcpServerRequest(BaseModel):
    name: str
    url: str
    # Each entry becomes a vault row delivered as that header. A bearer is the
    # header spelled out: {"Authorization": "Bearer <token>"} — the UI's Bearer
    # field composes it.
    secret_headers: dict[str, str] = {}
    # The secret headers are the adder's own, and every account sets its own.
    per_user: bool = False
    # The server signs in with OAuth at Connect. It takes no secret header, and
    # Connect chooses one shared grant or one for each person.
    is_oauth: bool = False


# The catalog file is operator input, so its entries parse through a
# discriminated union — each auth strategy carries exactly its own fields, and
# an unknown key is rejected (a stray key in a catalog is a typo, not
# ecosystem noise: entries are druks-shaped and never paste in unchanged).


class StaticAuth(BaseModel):
    # The operator supplies the token via the server's overlay row.
    model_config = {"extra": "forbid"}
    type: Literal["static"]


class OauthAuth(BaseModel):
    # The operator connects the server once (consent → stored grant); delivery
    # mints a short-lived access token from the grant per run.
    model_config = {"extra": "forbid"}
    type: Literal["oauth"]


class CatalogEntry(BaseModel):
    model_config = {"extra": "forbid"}
    url: NonBlank
    transport: Literal["http"] = "http"
    auth: Annotated[StaticAuth | OauthAuth, Field(discriminator="type")]
    # A catalog can ship a server dark — visible in settings, delivered to no
    # run until the operator turns it on (an oauth entry is unconnectable
    # before its first consent, so enabled-by-default would break every run).
    enabled: bool = True
