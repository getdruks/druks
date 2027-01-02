from enum import StrEnum


class FileState(StrEnum):
    """How a Workflow or Watcher file differs from what the worker loaded when it
    started."""

    LOADED = "loaded"
    # The worker loaded nothing of this name.
    NEW = "new"
    # The fingerprints differ, so the next start cancels the live runs.
    CHANGED = "changed"
    # The release no longer has the file.
    REMOVED = "removed"
