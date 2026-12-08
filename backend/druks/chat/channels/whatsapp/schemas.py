from datetime import datetime

from pydantic import AliasPath, ConfigDict, Field

from druks.schemas import Schema


class SessionResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    number: str | None = Field(None, validation_alias=AliasPath("identity", "number"))
    name: str | None = Field(None, validation_alias=AliasPath("identity", "name"))
    admin: str | None = Field(None, validation_alias=AliasPath("identity", "admin", "name"))
    # A public number that holds no is_open answers anyone.
    is_open: bool = Field(True, validation_alias=AliasPath("identity", "is_open"))
    test_phones: list[str] = Field([], validation_alias=AliasPath("identity", "test_phones"))
    is_phone_paired: bool = False
    identity_status: str | None
    revoked_at: datetime | None
    revoked_reason: str


class QrResponse(Schema):
    mimetype: str
    data: str
