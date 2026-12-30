from datetime import datetime
from typing import Annotated, Literal

from pydantic import AliasPath, BeforeValidator, ConfigDict, Field

from druks.accounts.schemas import AccountResponse
from druks.schemas import Schema

from .datastructures import Billing

SortedNames = Annotated[list[str], BeforeValidator(sorted)]


class ProviderResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    label: str
    billing_options: SortedNames
    # ``login`` runs the provider's own flow; ``token`` takes a pasted token.
    sign_in: Literal["login", "token"]


class ConnectChallengeResponse(Schema):
    method: Literal["code", "device"]
    connection_id: str
    authorize_url: str
    user_code: str | None = None
    poll_interval: int | None = None


class ProviderSubscriptionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    provider: str = Field(validation_alias="audience_name")
    # Display only. Druks never authorizes by it. None for a pasted token, which names no email.
    provider_email: str | None = Field(validation_alias=AliasPath("identity", "email"))
    expires_at: datetime | None
    refresh_token_expires_at: datetime | None
    updated_at: datetime
    last_refreshed_at: datetime | None
    revoked_at: datetime | None
    revoked_reason: str
    connected: bool = Field(validation_alias="is_connected")


class ProviderKeyResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    provider: str = Field(validation_alias="audience_name")
    key_tail: str
    updated_by: AccountResponse | None = Field(validation_alias="pasted_by")
    updated_at: datetime
    # The values of a directory provider's settings. A registered provider has none.
    settings: dict[str, str] = Field(
        default_factory=dict, validation_alias=AliasPath("identity", "settings")
    )
    # Whether druks.toml installed the key. Settings → Providers cannot replace or remove it.
    managed: bool = Field(validation_alias="is_managed")


class CatalogModel(Schema):
    id: str
    label: str


class ProviderCatalogResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    provider: str
    label: str
    # ``api_key`` for the shared list, ``subscription`` for the list of a login.
    billing: Billing
    models: list[CatalogModel]
    fetched_at: datetime


class ProviderDirectoryResponse(Schema):
    provider: str
    label: str
    documentation_url: str | None
    api_url: str
    key_variable: str
    settings: list[str]
