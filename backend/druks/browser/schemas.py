from datetime import datetime

from pydantic import ConfigDict

from druks.browser.enums import BrowserSessionPayloadFormat, BrowserSessionStatus
from druks.schemas import Schema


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
    payload_format: BrowserSessionPayloadFormat | None = None
    created_at: datetime | None = None
    last_refreshed_at: datetime | None = None
    last_used_at: datetime | None = None
