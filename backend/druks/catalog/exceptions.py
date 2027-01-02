from pathlib import Path

from druks.exceptions import DruksError


class NoReleaseError(DruksError):
    """The catalog was read before the process installed what it loaded."""

    def __init__(self) -> None:
        super().__init__("The installation has no release. Start Druks, which makes the first one.")


class CatalogMissingError(DruksError):
    """No process of this build and this druks.toml described the release."""

    def __init__(self, release_id: str) -> None:
        super().__init__(
            f"The release {release_id} has no catalog for this version of Druks and this "
            "druks.toml. Start Druks, which writes it."
        )


class SubjectOwnerError(DruksError):
    """A subject class says who sees a subject in a way that Druks cannot read from its
    table."""

    def __init__(self, module: str, name: str, reason: str) -> None:
        super().__init__(f"{module} declares the subject {name} {reason}")


class ReleaseNotFoundError(DruksError):
    """Druks does not have the files of the release that a person named. ``reason`` is a
    sentence."""


class ExportFolderError(DruksError):
    """Druks cannot write the files of a release to the folder that a person named."""

    def __init__(self, folder: Path) -> None:
        super().__init__(f"{folder} is not an empty folder. Name a new one.")


class ReleaseMovedError(DruksError):
    """Another release became the current one while this change was made."""

    def __init__(self, release_id: str | None) -> None:
        super().__init__(
            f"Release {release_id} is no longer current. Nothing changed. Read the files "
            "again, then make the change again."
        )
