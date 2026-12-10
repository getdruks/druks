from datetime import datetime

from pydantic import ConfigDict

from druks.browser.enums import BrowserSessionPayloadFormat, BrowserSessionStatus
from druks.schemas import Schema


class BrowserPermissionResponse(Schema):
    """An agent that the caller allowed on a profile. A permission with no agent
    is for the Bot of a conversation with no saved agent."""

    id: str
    agent_id: str | None
    agent_name: str | None


class BrowserSessionResponse(Schema):
    """A browser profile, or a site that an app states and that has no profile
    for the caller: that entry has no id and no owner."""

    model_config = ConfigDict(from_attributes=True)

    id: str | None = None
    site: str
    status: BrowserSessionStatus
    owner: str | None = None
    is_own: bool = False
    is_shared: bool = False
    is_read_only: bool = True
    # The names of the apps that state this site.
    apps: list[str] = []
    # The caller's own permissions on the profile; another person's are in no entry.
    agents: list[BrowserPermissionResponse] = []
    payload_format: BrowserSessionPayloadFormat | None = None
    created_at: datetime | None = None
    last_refreshed_at: datetime | None = None
    last_used_at: datetime | None = None
