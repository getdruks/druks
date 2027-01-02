"""The manifest files of a release, as the pages read and change them. Each process runs a new
release at once, but not one with another App file: only a start can load that, and until then
the files differ from what Druks runs."""

import asyncio
import logging
from collections import Counter
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Self, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.enums import MadeWith, ReleaseState
from druks.catalog.files import FOLDER, FileSet
from druks.catalog.models import Installation, Release, ReleaseFile
from druks.database import session_scope
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.models import Base

from . import check, exceptions, spec
from .candidate import Candidate
from .constants import NOTE, NOTE_NAME, RELEASE_LOCK
from .enums import FileState

# ast-grep-ignore: R21 -- ``files`` is the name of the files of a release here.
from .files import (
    AgentFile,
    ManifestFile,
    RunnableFile,
    StepFile,
    UntypedFile,
    WatcherFile,
    WorkflowFile,
)

logger = logging.getLogger(__name__)

FileClass = TypeVar("FileClass", bound=ManifestFile)


class ReleaseFiles:
    """The manifest files of a release as one request sees them, each read once. ``files`` holds
    each YAML file by file name, and then the files that nobody installed.

    Another request can install a release, so a write reads it again under ``RELEASE_LOCK``."""

    def __init__(self, files: list[ManifestFile]) -> None:
        self.files = files

    @classmethod
    def of(cls, release: FileSet) -> Self:
        """The YAML files that someone installed in ``release``."""
        sources = [source for source in release.own_files if source.kind != "Agent"]
        return cls([ManifestFile.of_source(source) for source in sources])

    @classmethod
    async def read_all(cls, session: AsyncSession, catalog: Catalog) -> Self:
        """The YAML files of the current release with what Druks runs of them, then each watcher
        of it that comes with a service."""
        release = await FileSet.current(session)
        sources = [source for source in release.files if source.kind != "Agent"]
        files = await asyncio.to_thread(
            lambda: [ManifestFile.of_source(source) for source in sources]
        )
        files = [file.with_loaded(catalog) for file in files]
        return cls(sorted(files, key=lambda file: not file.file_name))

    @classmethod
    async def check_all(cls, session: AsyncSession, catalog: Catalog) -> Self:
        """The files of ``read_all``, compared with what Druks runs, each with the problems that
        the release keeps of it. Then each workflow and each watcher that Druks runs until its
        next start although the release no longer has the file."""
        found = await cls.read_all(session, catalog)
        problems = await session.scalar(
            select(Release.problems).join(Installation, Installation.current_release == Release.id)
        )
        for file in found.files:
            if file.manifest and problems:
                lines = problems.get(file.file_name, [])
                file.refusals = [exceptions.Refusal(line) for line in lines]
        # The check refuses two files of one name. Until then, the later one counts.
        files_by_name = {file.name: file for file in found.files if file.manifest}
        manifests = cls([*files_by_name.values()]).manifests
        runnable = found.list_files(RunnableFile)
        for file in runnable:
            file.compare(manifests, catalog)
        found_names = {file.name for file in runnable if file.loaded}
        running = [catalog.get_file(kind) for kind in catalog.workflows]
        found.files += [
            ManifestFile.get_class(loaded.kind)(
                type_name=loaded.kind, name=loaded.name, loaded=loaded, state=FileState.REMOVED
            )
            for loaded in running
            # A class of Python has no manifest file.
            if loaded and loaded.name not in found_names
        ]
        return found

    @property
    def manifests(self) -> spec.ManifestSet:
        """What each file that Druks can read declares."""
        return spec.ManifestSet({file.path: file.manifest for file in self.files if file.manifest})

    def list_files(self, file_class: type[FileClass]) -> list[FileClass]:
        """Each file of ``file_class``, also when Druks cannot read it."""
        # ast-grep-ignore: rule-3 -- The class of a file says its type.
        return [file for file in self.files if isinstance(file, file_class)]

    @property
    def step_names(self) -> set[str]:
        return {file.name for file in self.list_files(StepFile)}

    def list_workflows(self) -> list[WorkflowFile]:
        """Each Workflow file that Druks can read or runs."""
        return [file for file in self.list_files(WorkflowFile) if file.shown_manifest]

    def get_workflow(self, name: str) -> WorkflowFile:
        """The file of ``list_workflows`` that names the workflow ``name``. When two files name
        it, the one with a refusal, because that is the file to change."""
        files = [file for file in self.list_workflows() if file.name == name]
        if not files:
            raise ObjectNotFound("workflow", {"name": name})
        return next((file for file in files if file.refusals), files[0])

    @classmethod
    def read_one(cls, release: FileSet, file_name: str) -> ManifestFile:
        """The file of ``get`` in ``release``, with no read of another file."""
        named = [source for source in release.own_files if source.file_name == file_name]
        return cls.of(FileSet(tuple(named))).get(file_name)

    def get(self, file_name: str) -> ManifestFile:
        """The YAML file ``file_name`` that someone installed."""
        for file in self.files:
            if file.file_name == file_name:
                return file
        raise ObjectNotFound("Manifest file", {"name": file_name})

    @staticmethod
    async def get_service_watcher(session: AsyncSession, name: str) -> WatcherFile:
        """The file of the watcher ``name`` that comes with a service, while its service is on
        and no installed file replaces it."""
        for source in (await FileSet.current(session)).files:
            if source.name == name and source.origin != FOLDER:
                return ManifestFile.of_source(source)
        raise ObjectNotFound("Watcher", {"name": name})

    @staticmethod
    async def list_agent_files(session: AsyncSession) -> list[AgentFile]:
        """Each Agent file of the current release, by file name. Two files that name one agent
        both have a refusal, because neither is the file of the agent."""
        release = await FileSet.current(session)
        files = [ManifestFile.of_source(file) for file in release.files if file.kind == "Agent"]
        refusals = AgentFile.list_double_refusals(files)
        for file in files:
            file.add_refusals(refusals)
        return files

    async def check_text(self, file: ManifestFile, text: str) -> ManifestFile:
        """``file`` with ``text`` in it, when ``text`` passes the check together with the other
        files of this release. Another file can keep a problem that it has already. The check is
        ``druks check manifest`` with no lint. It parses a script and runs none.

        Raise ``ManifestError`` with each refusal. A refusal of ``text`` has no path, and a
        refusal of another file has the path of that file."""
        if not file.can_edit:
            raise exceptions.ManifestError(
                f"Druks cannot edit a {file.type_name} file here. Install the changed file with "
                "`druks apps install`.",
                key="kind",
            )
        # A new file has no name before the check. This one is the path of no file of a release.
        path = file.path or Path("new")
        new = await asyncio.to_thread(
            ManifestFile.from_text, text, path=path, changed_at=Base.utc_now()
        )
        others = [other for other in self.files if other.path != path]
        try:
            await asyncio.to_thread(check.check_change, [*others, new], self.files, edited=path)
        except exceptions.ManifestError as error:
            raise exceptions.ManifestError(refusals=new.drop_own_path(error.refusals)) from error
        file.check_replacement(new)
        new.path = file.path or Path(f"{new.name}.yaml")
        return new

    @classmethod
    async def create(cls, text: str, editor: Account) -> ManifestFile:
        """Install ``text`` as the new file ``<name>.yaml``, when it passes ``check_text`` and
        ``ManifestFile.check_creation``."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            file = await cls.of(release)._save(release, UntypedFile(), text, editor)
        await cls._follow()
        return file

    @classmethod
    async def update(cls, file_name: str, text: str, changed_at: datetime, editor: Account) -> None:
        """Replace the file ``file_name`` with ``text``, when it passes ``check_text``. Raise
        ``ManifestError`` when the file changed after ``changed_at``, the time that its reader
        got with it."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            files = cls.of(release)
            file = files.get(file_name)
            if file.changed_at != changed_at:
                raise exceptions.ManifestError(
                    "The file changed after you opened it. Copy your text, open the file "
                    "again, and put your change in the new text."
                )
            await files._save(release, file, text, editor)
        await cls._follow()

    @classmethod
    async def remove(cls, file_name: str, editor: Account) -> None:
        """Install the release without the file ``file_name``. Raise ``ManifestError`` when
        another file names its workflow."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            files = cls.of(release)
            file = files.get(file_name)
            if not file.can_remove:
                raise exceptions.ManifestError("Delete only a Workflow file here.", key="kind")
            others = [other for other in files.files if other.path != file.path]
            # When two files have the name, the workflow stays.
            is_last = file.name not in {other.name for other in others}
            if file.manifest and is_last:
                refusals = [
                    exceptions.Refusal(
                        f"{other.file_name} names this workflow. Remove the name from that file "
                        "first."
                    )
                    for other in others
                    if other.names_workflow(file.name)
                ]
                if refusals:
                    raise exceptions.ManifestError(refusals=refusals)
            dropped = release.drop(file_name)
            await Candidate(release, dropped, MadeWith.API, editor.id).install()
        await cls._follow()

    async def _save(
        self, release: FileSet, file: ManifestFile, text: str, editor: Account
    ) -> ManifestFile:
        """Make the release that has ``file`` with ``text``. These are the files of
        ``release``."""
        try:
            new = await self.check_text(file, text)
            if not file.path:
                new.check_creation({each.file_name for each in release.own_files})
        except exceptions.ManifestError as error:
            problems = [refusal.page_text for refusal in error.refusals]
            candidate = Candidate(release, release, MadeWith.API, editor.id)
            await candidate.refuse({file.file_name or "": problems})
            raise
        await Candidate(release, release.put([new.source]), MadeWith.API, editor.id).install()
        return new

    @staticmethod
    async def _read_parent() -> FileSet:
        """The current release, after each change of it that did not commit yet. A save of an
        agent commits after it let the lock of the release go."""
        async with session_scope() as session:
            await Installation.lock(session)
            return await FileSet.current(session)

    @staticmethod
    async def _follow() -> None:
        """Move this process to the release that it installed, so that the next read of the
        person who saved the file shows it. The worker takes the lock of the release for the
        agents, so the caller does not hold it."""
        # The pointer moves the agents, and an agent reads its file.
        from .pointer import pointer  # noqa: PLC0415

        await pointer.follow()

    @staticmethod
    def read_folder(folder: Path) -> list[ManifestFile]:
        """Each manifest file of ``folder``, by file name: a YAML file, and a Markdown file
        whose keys give ``kind: Agent``."""
        paths = [*ManifestFile.list_paths(folder), *AgentFile.list_paths(folder)]
        files = [ManifestFile.load(path) for path in sorted(paths) if path.is_file()]
        return [
            file for file in files if file.path.suffix == ManifestFile.suffix or file.declares_agent
        ]

    @classmethod
    def read_paths(cls, paths: Sequence[Path]) -> list[ManifestFile]:
        """Each file of ``paths``, and each manifest file of a folder of ``paths``."""
        files = []
        for path in paths:
            if path.is_dir():
                found = cls.read_folder(path)
                if not found:
                    raise exceptions.ManifestFolderError(f"The folder {path} has no manifest file.")
                files += found
            elif not path.is_file():
                raise exceptions.ManifestFolderError(
                    f"There is no file or folder {path}. To install the files of a repository, "
                    "clone it, then give its folder."
                )
            elif path.suffix not in (ManifestFile.suffix, AgentFile.suffix):
                raise exceptions.ManifestFolderError(
                    f"{path} is no manifest file. The name of one ends with .yaml, or with .md "
                    "for an agent."
                )
            else:
                files.append(ManifestFile.load(path))
        return files

    @classmethod
    async def install_first_folder(cls, folder: Path) -> None:
        """Install the files of ``folder``, where an installation had its manifest files before
        Druks kept them in Postgres. This happens once: not when Druks read such a folder
        already, and not after someone installed a file. ``Release.get_refused_folder`` says
        when Druks refused the YAML files."""
        was_read = select(Release).where(
            (Release.made_with != MadeWith.BOOT) | (Release.state == ReleaseState.REFUSED)
        )
        has_files = select(ReleaseFile).where(ReleaseFile.origin == FOLDER)
        async with session_scope() as session:
            if await session.scalar(select(was_read.exists() | has_files.exists())):
                return
            parent = await FileSet.current(session)
        if files := cls.read_folder(folder):
            with suppress(exceptions.CandidateRefusedError):
                await cls._install_all(files, parent, MadeWith.BOOT)
                logger.info("Installed the %d manifest files of %s.", len(files), folder)
                # The folder can be read-only. The note only helps a person who looks there.
                with suppress(OSError):
                    (folder / NOTE_NAME).write_text(NOTE)

    @classmethod
    async def install(cls, paths: Sequence[Path], *, is_whole: bool) -> tuple[FileSet, Release]:
        """Install the files of ``paths``, and with ``is_whole`` no other file. Return the files
        of the release before, and the current release."""
        files = cls.read_paths(paths)
        async with session_scope() as session:
            parent = await FileSet.current(session)
        release_id = await cls._install_all(files, parent, MadeWith.CLI, is_whole=is_whole)
        async with session_scope() as session:
            if is_whole:
                await Release.drop_refused_folder(session)
            return parent, await session.get_one(Release, release_id)

    @classmethod
    async def _install_all(
        cls,
        files: list[ManifestFile],
        parent: FileSet,
        made_with: MadeWith,
        *,
        is_whole: bool = False,
    ) -> str:
        """Make the release that has ``files`` and, unless they are ``is_whole``, the other
        files of ``parent``. Return its id."""
        # A release cannot hold these files, so no check of a release can name them. A file with
        # no text in it is not one of them.
        # ast-grep-ignore: rule-2
        problems = {file.path.name: file.problems for file in files if file.text is None}
        for name, count in Counter(file.path.name for file in files).items():
            if count > 1:
                problems[name] = ["Two of the files have this name. Rename one of them."]
        readable = [file for file in files if file.path.name not in problems]
        sources = ManifestFile.list_sources(readable)
        candidate = Candidate(parent, parent.put(sources, is_whole=is_whole), made_with)
        if problems:
            raise await candidate.refuse(problems)
        return await candidate.install()
