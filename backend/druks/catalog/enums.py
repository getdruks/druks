from enum import StrEnum


class ReleaseState(StrEnum):
    # The files have a problem, so the release never became current. It holds no file.
    REFUSED = "refused"
    # The release is current, or was.
    LIVE = "live"
    # Nothing used the release any more, and Druks removed its files and its catalog.
    REMOVED = "removed"


class MadeWith(StrEnum):
    """What made a release."""

    # A save on a page.
    API = "api"
    # ``druks apps install``.
    CLI = "cli"
    # Druks itself: the first start, or a start with other code than the release before.
    BOOT = "boot"
