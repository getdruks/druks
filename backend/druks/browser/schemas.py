from datetime import datetime

from pydantic import ConfigDict

from druks.browser.enums import BrowserProfilePayloadFormat, BrowserSessionStatus
from druks.schemas import Schema


class BrowserPermissionResponse(Schema):
    """A chat whose agent the caller allowed on a profile, and when the permission ends."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    title: str | None
    expires_at: datetime


class BrowserProfileResponse(Schema):
    """A browser profile, or a site that an app states and that has no profile
    for the caller: that entry has no id."""

    model_config = ConfigDict(from_attributes=True)

    id: str | None = None
    site: str
    status: BrowserSessionStatus
    is_own: bool = False
    is_shared: bool = False
    is_read_only: bool = True
    # The names of the apps that state this site.
    apps: list[str] = []
    # The caller's own permissions on the profile; another person's are in no entry.
    permissions: list[BrowserPermissionResponse] = []
    payload_format: BrowserProfilePayloadFormat | None = None
    created_at: datetime | None = None
    last_refreshed_at: datetime | None = None
    last_used_at: datetime | None = None
