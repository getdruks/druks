from enum import StrEnum


class FileState(StrEnum):
    """How a Workflow or Watcher file differs from what Druks runs. A file differs only while
    the release waits for a start of Druks, because one of its App files changed."""

    LOADED = "loaded"
    # Druks runs nothing of this name.
    NEW = "new"
    # Also a file that Druks cannot read.
    CHANGED = "changed"
    # The release no longer has the file.
    REMOVED = "removed"
