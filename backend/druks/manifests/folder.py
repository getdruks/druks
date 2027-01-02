"""The manifests folder, as the pages read and change it. Druks loads a file only when it
starts, so the folder can differ from what this process runs."""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Self, TypeVar

from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.settings import get_settings

from . import check, spec
from .constants import FOLDER_LOCK
from .enums import FileState
from .exceptions import ManifestError, Refusal

# ast-grep-ignore: R21 -- ``files`` is the name of the files of a folder here.
from .files import (
    AgentFile,
    ManifestFile,
    RunnableFile,
    StepFile,
    UntypedFile,
    WatcherFile,
    WorkflowFile,
)

FileClass = TypeVar("FileClass", bound=ManifestFile)


class ManifestFolder:
    """The manifest files as one request sees them, each read once. ``files`` holds each YAML
    file of the folder by file name, and then the files that the folder does not have.

    Another request can change the folder, so a write reads it again under ``FOLDER_LOCK``."""

    def __init__(self, files: list[ManifestFile]) -> None:
        self.files = files

    @staticmethod
    def list_paths(*, follows_links: bool) -> list[Path]:
        """The path of each YAML file of the folder. ``follows_links`` is the one of
        ``ManifestFile.list_paths``."""
        return ManifestFile.list_paths(get_settings().manifests_dir, follows_links=follows_links)

    @classmethod
    async def read(cls, *, follows_links: bool, beside: ManifestFile | None = None) -> Self:
        """The YAML files of the folder without the file ``beside``. A page shows no file behind
        a link, and ``follows_links`` reads the files that the next start reads."""
        paths = cls.list_paths(follows_links=follows_links)
        if beside:
            paths = [path for path in paths if path != beside.path]
        return cls([await ManifestFile.read(path, follows_links=follows_links) for path in paths])

    @classmethod
    async def read_all(cls) -> Self:
        """The YAML files of the folder with what this process runs of them, then each watcher
        that comes with a service and that no file of the folder replaces. A file that Druks
        cannot read replaces a watcher too."""
        folder, _ = await cls._read_installation()
        return folder

    @classmethod
    async def check_all(cls) -> Self:
        """The files of ``read_all``, checked together and compared with what this process
        runs. Then each workflow and each watcher that it runs until its next start although
        the folder no longer has the file.

        As the start does, this checks the names only when Druks can read each file, because
        a name can point to a file that it cannot read."""
        folder, refusals = await cls._read_installation()
        files = folder.files
        if all(file.manifest for file in files):
            if not refusals:
                installation = check.Installation(folder.manifests, lint=False)
                refusals = await asyncio.to_thread(installation.list_refusals)
            for file in files:
                file.add_refusals(refusals)
        # The check refuses two files of one name. Until then, the later one counts.
        files_by_name = {file.name: file for file in files if file.manifest}
        manifests = ManifestFolder(list(files_by_name.values())).manifests
        running = RunnableFile.list_running()
        for file in folder.list_files(RunnableFile):
            file.compare(manifests)
            if file.loaded:
                running.pop(file.name, None)
        files += [
            ManifestFile.get_class(loaded.kind)(
                type_name=loaded.kind, name=name, loaded=loaded, state=FileState.REMOVED
            )
            for name, loaded in running.items()
        ]
        return folder

    @classmethod
    async def _read_installation(cls) -> tuple[Self, list[Refusal]]:
        """The folder of ``read_all``, and a refusal for each service that a file names and whose
        library is not installed."""
        folder = await cls.read(follows_links=False)
        running = RunnableFile.list_running()
        files = [file.with_loaded(running) for file in folder.files]
        manifests = {file.path: file.next_manifest for file in files if file.next_manifest}
        watchers, refusals = check.find_service_watchers(spec.ManifestSet(manifests))
        names = {file.name for file in files}
        files += [file.with_loaded(running) for file in watchers if file.name not in names]
        return cls(files), refusals

    @property
    def manifests(self) -> spec.ManifestSet:
        """What each file that Druks can read declares."""
        return spec.ManifestSet({file.path: file.manifest for file in self.files if file.manifest})

    def list_files(self, file_class: type[FileClass]) -> list[FileClass]:
        """Each file of ``file_class``, such as ``WatcherFile``, also when Druks cannot read it."""
        # ast-grep-ignore: rule-3 -- The class of a file says its type.
        return [file for file in self.files if isinstance(file, file_class)]

    @property
    def step_names(self) -> set[str]:
        """The name of each Step file. No page shows a link, so the file behind one is out."""
        return {file.name for file in self.list_files(StepFile) if not file.path.is_symlink()}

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
    async def get(cls, file_name: str) -> ManifestFile:
        """The file ``file_name`` of the folder, with no read of another file. The name comes
        from a browser, so it only picks a file that the folder has. Raise ``ManifestError``
        when the file is no text, because nothing then says which type of file a save or a
        delete changes."""
        for path in cls.list_paths(follows_links=False):
            if path.name == file_name:
                file = await ManifestFile.read(path, follows_links=False)
                # ast-grep-ignore: rule-2 -- An empty file has a text.
                if file.text is None:
                    raise ManifestError(refusals=file.refusals)
                return file
        raise ObjectNotFound("Manifest file", {"name": file_name})

    @classmethod
    async def get_service_watcher(cls, name: str) -> WatcherFile:
        """The file of the watcher ``name`` that comes with a service, while its service is on
        and no file of the folder replaces it. Any file can name the service or replace the
        watcher, so this reads each of them."""
        for file in (await cls.read_all()).files:
            if file.name == name and not file.file_name:
                return file
        raise ObjectNotFound("Watcher", {"name": name})

    @staticmethod
    async def list_agent_files(loaded_file_names: set[str]) -> list[AgentFile]:
        """Each Agent file of the folder, by file name. A Markdown file is an Agent file when
        its keys give ``kind: Agent``. A file of ``loaded_file_names`` is the file of an agent,
        so it is an Agent file also when Druks cannot read it. Two files that name one agent
        both have a refusal, because neither is the file of the agent."""
        # A link to an Agent file is in the list, so that the admin gets its refusal.
        paths = AgentFile.list_paths(get_settings().manifests_dir, follows_links=True)
        files = [await AgentFile.read(path, follows_links=False) for path in paths]
        files = [
            file for file in files if file.declares_agent or file.file_name in loaded_file_names
        ]
        refusals = AgentFile.list_double_refusals(files)
        for file in files:
            file.add_refusals(refusals)
        return files

    async def check_text(self, file: ManifestFile, text: str) -> ManifestFile:
        """``file`` with ``text`` in it, when ``text`` passes the check together with the other
        files of this folder. The check is ``druks check manifest`` with no lint. It parses a
        script and runs none.

        Raise ``ManifestError`` with each refusal. A refusal of ``text`` has no path, and a
        refusal of another file has the path of that file."""
        if not file.can_edit:
            raise ManifestError(
                f"Druks cannot edit a {file.type_name} file here. Change it on the server.",
                key="kind",
            )
        # A new file has no name before the check. This one is the path of no file of the folder.
        path = file.path or Path("new")
        new = await asyncio.to_thread(ManifestFile.from_text, text, path=path)
        others = [other for other in self.files if other.path != path]
        try:
            await asyncio.to_thread(check.check_files, [*others, new])
        except ManifestError as error:
            raise ManifestError(refusals=new.drop_own_path(error.refusals)) from error
        file.check_replacement(new)
        new.path = file.path or get_settings().manifests_dir / f"{new.name}.yaml"
        return new

    @classmethod
    async def create(cls, text: str) -> ManifestFile:
        """Put ``text`` in the folder as the new file ``<name>.yaml``, when it passes
        ``check_text`` and ``ManifestFile.check_creation``."""
        async with lock(FOLDER_LOCK):
            folder = await cls.read(follows_links=True)
            file = await folder.check_text(UntypedFile(), text)
            file.check_creation()
            file.write()
        return file

    @classmethod
    async def update(cls, file_name: str, text: str, changed_at: datetime) -> None:
        """Replace the file ``file_name`` of the folder with ``text``, when it passes
        ``check_text``. Raise ``ManifestError`` when the file changed after ``changed_at``, the
        time that its reader got with it."""
        async with lock(FOLDER_LOCK):
            file = await cls.get(file_name)
            if file.changed_at != changed_at:
                raise ManifestError(
                    "The file changed after you opened it. Copy your text, open the file "
                    "again, and put your change in the new text."
                )
            folder = await cls.read(follows_links=True, beside=file)
            changed = await folder.check_text(file, text)
            changed.write()

    @classmethod
    async def remove(cls, file_name: str) -> None:
        """Remove the file ``file_name`` from the folder. Raise ``ManifestError`` when another
        file names its workflow. A file that Druks cannot read goes also then, because an admin
        can save no other file while the folder has it."""
        async with lock(FOLDER_LOCK):
            file = await cls.get(file_name)
            if not file.can_remove:
                raise ManifestError("Delete only a Workflow file here.", key="kind")
            others = (await cls.read(follows_links=False, beside=file)).files
            # When two files have the name, the workflow stays.
            is_last = file.name not in {other.name for other in others}
            if file.manifest and is_last:
                refusals = [
                    Refusal(
                        f"{other.file_name} names this workflow. Remove the name from that file "
                        "first."
                    )
                    for other in others
                    if other.names_workflow(file.name)
                ]
                if refusals:
                    raise ManifestError(refusals=refusals)
            file.path.unlink()
