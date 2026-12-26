from collections.abc import Collection
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from druks.browser.enums import BrowserSessionStatus
from druks.schemas import Schema
from druks.ui import FileSummary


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
    created_at: datetime | None = None
    last_refreshed_at: datetime | None = None
    last_used_at: datetime | None = None


def _is_served(host: str, site: str) -> bool:
    """Whether the site serves the host: the host is the site, or a subdomain of it."""
    return host == site or host.endswith(f".{site}")


class StorageCookie(BaseModel):
    model_config = ConfigDict(extra="allow")

    domain: str

    def is_for(self, sites: Collection[str]) -> bool:
        """Whether a page of one of the sites gets the cookie. A page of a subdomain of
        a site is a page of that site, and a cookie of a parent domain goes to each
        page below that domain."""
        domain = self.domain.removeprefix(".").lower()
        return any(_is_served(domain, site) or _is_served(site, domain) for site in sites)


class StorageOrigin(BaseModel):
    model_config = ConfigDict(extra="allow")

    origin: str

    def is_for(self, sites: Collection[str]) -> bool:
        """Whether one of the sites serves the origin."""
        host = urlsplit(self.origin).hostname or ""
        return any(_is_served(host, site) for site in sites)


class StorageState(BaseModel):
    """The state of a browser as Playwright keeps it: its cookies, and the storage of
    each origin."""

    cookies: list[StorageCookie] = []
    origins: list[StorageOrigin] = []

    def __add__(self, other: "StorageState") -> "StorageState":
        return StorageState(
            cookies=[*self.cookies, *other.cookies], origins=[*self.origins, *other.origins]
        )

    def split(self, sites: Collection[str]) -> tuple["StorageState", "StorageState"]:
        """The part of the state that the sites use, and the rest of it. A site uses
        each cookie that a page of it gets, and the storage of each origin that it
        serves."""
        part = StorageState(
            cookies=[cookie for cookie in self.cookies if cookie.is_for(sites)],
            origins=[origin for origin in self.origins if origin.is_for(sites)],
        )
        rest = StorageState(
            cookies=[cookie for cookie in self.cookies if not cookie.is_for(sites)],
            origins=[origin for origin in self.origins if not origin.is_for(sites)],
        )
        return part, rest


class BrowserRecordingResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    site: str | None
    profile_id: str | None
    conversation_id: str | None
    agent_call_id: str | None
    run_id: str | None
    # None for a chat that has no title yet, or after the chat or the run is gone.
    title: str | None
    agent: str | None
    started_at: datetime
    expires_at: datetime
    is_open: bool
    has_screen: bool
    can_delete: bool
    screenshot: FileSummary | None
    duration: float


class BrowserEntryResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    started_at: datetime
    elapsed: float
    screenshot: FileSummary | None
    screen_recording: FileSummary | None
    click: dict[str, float] | None
    step: str | None
    address: str | None


class BrowserRecordingDetail(BrowserRecordingResponse):
    entries: list[BrowserEntryResponse]
