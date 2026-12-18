from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, Field

from druks.schemas import Schema

if TYPE_CHECKING:
    from druks.secrets.models import VaultSecret
    from druks.services.base import Service
    from druks.services.models import ServiceFacts


# The settings-form field vocabulary (label/help/type), minus everything a
# write-only paste form has no use for (values, defaults, overrides).
class ServiceFieldSpec(Schema):
    name: str
    label: str
    help: str
    type: str
    multiline: bool
    is_required: bool


class ConnectionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str = Field(validation_alias="audience_name")
    scopes: list[str] | None
    # The apps and the Workflow files that the person lets run on the sign-in.
    apps: list[str]
    identity: dict[str, Any]
    identity_status: str | None
    identity_error: str | None
    connected_at: datetime = Field(validation_alias="updated_at")
    revoked_at: datetime | None
    revoked_reason: str


class ServiceFactsResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    # The row that the service read through: its card, or a sign-in of ``connections``.
    secret_id: str
    facts: dict[str, str | list[str]]
    fetched_at: datetime


class ServiceResponse(Schema):
    # Connection state and identity facts only — never a stored secret.
    slug: str
    title: str
    description: str
    required: bool
    connected: bool
    managed: bool
    managed_by: str
    facts: dict[str, Any]
    connected_at: datetime | None
    fields: list[ServiceFieldSpec]
    create_url: str
    install_url: str
    is_oauth: bool
    scopes: list[str]
    used_by: list[str]
    # The apps and the Workflow files that a person lets run on a sign-in of the service.
    sign_in_apps: list[str]
    # The apps of sign_in_apps that show the items of a sign-in to the people of the app.
    shared_apps: list[str]
    connections: list[ConnectionResponse]
    # What agents are told about the provider, as the service read it.
    fetched_facts: list[ServiceFactsResponse]

    @classmethod
    def from_row(
        cls,
        service: "type[Service]",
        row: "VaultSecret | None",
        connections: "list[VaultSecret] | None" = None,
        *,
        fetched_facts: "list[ServiceFacts] | None" = None,
        connected: bool,
        managed: bool = False,
        managed_by: str = "",
        install_url: str = "",
    ) -> "ServiceResponse":
        return cls(
            slug=service.slug,
            title=service.title,
            description=service.description,
            required=service.required,
            connected=connected,
            managed=managed,
            managed_by=managed_by if managed else "",
            facts=row.identity if row else {},
            connected_at=row.updated_at if connected else None,
            fields=[ServiceFieldSpec(**spec) for spec in service.connect_fields()],
            create_url=service.get_create_url(),
            install_url=install_url,
            is_oauth=service.Authentication.has_sign_in(),
            scopes=list(service.scopes()),
            used_by=[declaration.label for declaration in service.declarations()],
            sign_in_apps=service.list_sign_in_apps(),
            shared_apps=service.list_shared_apps(),
            connections=connections or [],
            fetched_facts=fetched_facts or [],
        )
