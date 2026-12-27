from datetime import datetime

from pydantic import ConfigDict, Field

from druks.schemas import Schema


class ConnectionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str = Field(validation_alias="audience_name")
    # What the sign-in is to, with its namespace: ``service:<slug>`` or ``mcp:<name>``.
    audience: str
    scopes: list[str] | None
    # The apps and the Workflow files that the person lets run on the sign-in.
    apps: list[str]
    identity: dict
    identity_status: str | None
    identity_error: str | None
    connected_at: datetime = Field(validation_alias="updated_at")
    revoked_at: datetime | None
    revoked_reason: str
