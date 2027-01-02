"""The manifest files of a release, and the ones that this process loaded."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import ClassVar, Self

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.models import Base
from druks.settings import get_settings

from .exceptions import ExportFolderError
from .models import Installation, ManifestText, ReleaseFile

# The origin of a file that someone installed. That of a watcher that comes with a service is
# ``service:<slug>``.
FOLDER = "folder"


@dataclass(frozen=True)
class SourceFile:
    """One manifest file, as a person or a service wrote it."""

    kind: str
    name: str
    # The name of the file when Druks writes the release out.
    file_name: str
    text: str
    origin: str = FOLDER
    changed_at: datetime = field(default_factory=Base.utc_now, compare=False)

    @cached_property
    def digest(self) -> str:
        return sha256(self.text.encode()).hexdigest()


@dataclass(frozen=True)
class FileSet:
    """The manifest files of one release."""

    # The files that this process loaded at its start.
    loaded: ClassVar["FileSet"]
    # What this process loads in place of the current release. The process that checks a
    # candidate loads the files of that candidate, and a test the files that it wrote.
    given: ClassVar["FileSet | None"] = None

    files: tuple[SourceFile, ...] = ()
    # None for files that no release holds.
    release_id: str | None = None

    @cached_property
    def digest(self) -> str:
        """The same for two sets with the same files. A file with another name is another
        file, because an export writes that name."""
        content = sorted((file.kind, file.name, file.file_name, file.digest) for file in self.files)
        return sha256(json.dumps(content).encode()).hexdigest()

    @property
    def own_files(self) -> tuple[SourceFile, ...]:
        """The files that someone installed: all but the watchers that come with a service."""
        return tuple(file for file in self.files if file.origin == FOLDER)

    @property
    def texts(self) -> dict[Path, str]:
        """The text of each installed file, by file name."""
        return {Path(file.file_name): file.text for file in self.own_files}

    def put(self, files: Sequence[SourceFile], *, is_whole: bool = False) -> Self:
        """These files and ``files``. Each new one takes the place of the installed file with
        its file name, and of the one with its kind and name. With ``is_whole`` no other
        installed file stays."""
        # A file that became wrong has the kind and the name of its install, which nobody can
        # read from its text any more.
        installed = {(file.file_name, file.digest): file for file in self.own_files}
        files = [installed.get((file.file_name, file.digest), file) for file in files]
        file_names = {file.file_name for file in files}
        names = {(file.kind, file.name) for file in files}
        kept = (
            file
            for file in self.files
            if file.origin != FOLDER
            or not (is_whole or file.file_name in file_names or (file.kind, file.name) in names)
        )
        return type(self)(self._keep_times([*kept, *files]))

    def drop(self, kind: str, name: str) -> Self:
        """These files without the installed file of this kind and name."""
        dropped = (FOLDER, kind, name)
        kept = (file for file in self.files if (file.origin, file.kind, file.name) != dropped)
        return type(self)(tuple(kept))

    def replace_service_files(self, files: Iterable[SourceFile]) -> Self:
        """The same release with ``files`` as the watchers that come with a service."""
        return replace(self, files=self._keep_times([*self.own_files, *files]))

    def _keep_times(self, files: Iterable[SourceFile]) -> tuple[SourceFile, ...]:
        # Two files that differ only in their time are equal.
        known = {file: file for file in self.files}
        return tuple(known.get(file, file) for file in files)

    def list_changes(self, before: "FileSet") -> list[tuple[str, SourceFile]]:
        """Each installed file that differs from ``before``, by kind and name, with the word
        for the change."""
        old = {(file.kind, file.name): file for file in before.own_files}
        new = {(file.kind, file.name): file for file in self.own_files}
        changes = []
        for key in sorted(old | new):
            if key not in old:
                changes.append(("Added", new[key]))
            elif key not in new:
                changes.append(("Removed", old[key]))
            elif old[key].digest != new[key].digest:
                changes.append(("Changed", new[key]))
            elif old[key].file_name != new[key].file_name:
                changes.append(("Renamed", new[key]))
        return changes

    def write(self, folder: Path) -> None:
        """Write each installed file to ``folder``. A watcher that comes with a service is not
        among them, because the service brings it."""
        if folder.exists() and not (folder.is_dir() and not any(folder.iterdir())):
            raise ExportFolderError(folder)
        folder.mkdir(parents=True, exist_ok=True)
        for file in self.own_files:
            # Not write_text, which can change the line ends.
            (folder / file.file_name).write_bytes(file.text.encode())

    @staticmethod
    def _select(release_id: str):
        return (
            select(
                ReleaseFile.kind,
                ReleaseFile.name,
                ReleaseFile.file_name,
                ManifestText.text,
                ReleaseFile.origin,
                ReleaseFile.changed_at,
            )
            .join(ManifestText, ManifestText.digest == ReleaseFile.digest)
            .where(ReleaseFile.release_id == release_id)
        )

    @classmethod
    def _from_rows(cls, release_id: str | None, rows: Iterable) -> Self:
        files = sorted((SourceFile(*row) for row in rows), key=lambda file: file.file_name)
        return cls(tuple(files), release_id)

    @classmethod
    async def of(cls, session: AsyncSession, release_id: str | None) -> Self:
        return cls._from_rows(release_id, await session.execute(cls._select(release_id)))

    @classmethod
    async def current(cls, session: AsyncSession) -> Self:
        """The files of the current release. A process loads them at its next start."""
        return await cls.of(session, await session.scalar(select(Installation.current_release)))

    @classmethod
    def read_start(cls) -> "FileSet":
        """The files that this process has to load."""
        return cls.given or cls.read_current()

    @classmethod
    def read_current(cls) -> Self:
        """``current``, for a process that has no event loop yet. A database that no
        ``druks init-db`` changed has no release."""
        from druks.database import create_engine_from_url  # noqa: PLC0415

        engine = create_engine_from_url(get_settings().database_url.get_secret_value())
        try:
            with engine.connect() as connection:
                if not inspect(connection).has_table(ReleaseFile.__tablename__):
                    return cls()
                release_id = connection.scalar(select(Installation.current_release))
                return cls._from_rows(release_id, connection.execute(cls._select(release_id)))
        finally:
            engine.dispose()


FileSet.loaded = FileSet()
