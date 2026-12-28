from datetime import datetime

from druks.schemas import Schema
from druks.secrets.schemas import ConnectionResponse


class ServiceFieldSpec(Schema):
    name: str
    label: str
    help: str
    type: str
    multiline: bool
    is_required: bool


class ServiceResponse(Schema):
    # Connection state and identity facts only — never a stored secret.
    slug: str
    title: str
    description: str
    docs: str
    logo: str | None
    is_set_up: bool
    shared_methods: list[str]
    connected_method: str | None
    methods: dict[str, list[str]]
    webhook_secret_stored_in: str | None
    people_count: int
    grant: ConnectionResponse | None
    stopped_at: datetime | None = None
    stopped_reason: str | None = None
    uses_company_login: bool
    callback_url: str | None
    returns_credentials: bool
    has_install: bool
    saved_secrets: list[str]
    scope_apps: dict[str, list[str]]
    connected: bool
    managed: bool
    managed_by: str | None
    facts: dict
    connected_at: datetime | None
    fields: list[ServiceFieldSpec]
    create_url: str | None
    install_url: str | None
    is_oauth: bool
    scopes: list[str]
    identity_scopes: list[str]
    # False when a new sign-in of a person ends their other sign-ins at the service.
    multiple_accounts: bool
    used_by: list[str]
    # The apps and the Workflow files that a person lets run on a sign-in of the service.
    sign_in_apps: list[str]
    # The apps of sign_in_apps that show the items of a sign-in to the people of the app.
    shared_apps: list[str]
    connections: list[ConnectionResponse]
    webhook_refused_at: datetime | None
