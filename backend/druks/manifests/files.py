"""The manifest files of the current release, as the pages read and change them. Druks loads
them only when it starts, so they can differ from what the worker runs."""

import asyncio
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.enums import MadeWith, ReleaseState
from druks.catalog.files import FOLDER, FileSet, SourceFile
from druks.catalog.models import Installation, Release, ReleaseFile
from druks.database import session_scope
from druks.exceptions import ObjectNotFound
from druks.locks import lock

from . import check, spec
from .candidate import Candidate
from .constants import NOTE, NOTE_NAME, RELEASE_LOCK
from .enums import FileState
from .exceptions import CandidateRefusedError, ManifestError, ManifestFolderError

logger = logging.getLogger(__name__)

# The start of a refusal of another file than the one that a person edits.
OTHER_FILE = re.compile(r"[^:]+\.yaml: ")


@dataclass
class ManifestFile:
    """One manifest file, of any of the six types. ``manifest`` is what the file declares,
    and ``None`` when Druks cannot read the file. ``problems`` says why Druks refuses the
    file, one text for each problem.

    ``loaded`` is the manifest of this kind and name that the worker runs. Druks runs a
    Workflow file and a Watcher file, so only these two have it, and only they have a
    ``state``.

    ``path`` is ``None`` for a new file with no name yet, and for a file that the release no
    longer has. A file of a release has a path with no folder."""

    path: Path | None = None
    # None for a file that is no UTF-8 text.
    text: str | None = None
    kind: str | None = None
    name: str | None = None
    manifest: spec.Manifest | None = None
    loaded: spec.Manifest | None = None
    state: FileState | None = None
    problems: list[str] = field(default_factory=list)
    changed_at: datetime | None = None
    origin: str = FOLDER

    @property
    def file_name(self) -> str | None:
        """The name of the file. It is ``None`` for a watcher that comes with a service, which
        no page changes."""
        return self.path.name if self.path and self.origin == FOLDER else None

    @property
    def title(self) -> str:
        return spec.make_label(self.name or self.path.stem)

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        """What a page shows: what the worker runs, or else what the file declares."""
        return self.loaded or self.manifest

    @property
    def source(self) -> SourceFile:
        """This file as a release holds it."""
        return SourceFile(
            kind=self.kind,
            name=self.name,
            file_name=self.path.name,
            text=self.text,
            changed_at=self.changed_at,
        )

    @classmethod
    def of_source(cls, source: SourceFile) -> Self:
        """The file ``source`` of a release, with the problems that it has by itself."""
        folder = "" if source.origin == FOLDER else source.origin
        file = cls(
            path=Path(folder, source.file_name),
            text=source.text,
            kind=source.kind,
            name=source.name,
            changed_at=source.changed_at,
            origin=source.origin,
        )
        file._parse()
        return file

    @classmethod
    def read(cls, path: Path) -> Self:
        """The file at ``path`` of the disk, with the problems that it has by itself."""
        file = cls(path=path)
        try:
            file.changed_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            file.text = check.read_file(path)
        except ManifestError as error:
            file.problems = [str(error)]
        except OSError as error:
            file.problems = [error.strerror]
        else:
            file._parse()
            if file.manifest:
                file.kind, file.name = file.manifest.kind, file.manifest.name
        return file

    @classmethod
    def read_folder(cls, folder: Path) -> list[Self]:
        """Each manifest file of ``folder``, by file name: a YAML file, and a Markdown file
        whose keys give ``kind: Agent``."""
        paths = [*folder.glob("*.yaml"), *folder.glob("*.md")]
        files = [cls.read(path) for path in sorted(paths) if path.is_file()]
        return [file for file in files if file.path.suffix == ".yaml" or file.is_agent_file]

    @classmethod
    def read_paths(cls, paths: Sequence[Path]) -> list[Self]:
        """Each file of ``paths``, and each manifest file of a folder of ``paths``."""
        files = []
        for path in paths:
            if path.is_dir():
                found = cls.read_folder(path)
                if not found:
                    raise ManifestFolderError(f"The folder {path} has no manifest file.")
                files += found
            elif not path.is_file():
                raise ManifestFolderError(
                    f"There is no file or folder {path}. To install the files of a repository, "
                    "clone it, then give its folder."
                )
            elif path.suffix not in (".yaml", ".md"):
                raise ManifestFolderError(
                    f"{path} is no manifest file. The name of one ends with .yaml, or with .md "
                    "for an agent."
                )
            else:
                files.append(cls.read(path))
        return files

    @classmethod
    def list_sources(cls, files: Sequence[Self]) -> list[SourceFile]:
        """``files`` as a release holds them, also a wrong one, which goes by the kind and the
        name that its text gives. A release holds one file of each kind and name, so the
        second file of a name goes by its file name, which is the name of no agent."""
        sources = {}
        for file in files:
            declared = dict(re.findall(r"^(kind|name):[ \t]*(\S+)", file.text, re.MULTILINE))
            kind = "Agent" if file.path.suffix == ".md" else file.kind or declared.get("kind", "")
            name = file.name or declared.get("name", file.path.stem)
            if (kind, name) in sources:
                name = file.path.name
            sources[kind, name] = replace(file, kind=kind, name=name).source
        return [*sources.values()]

    @property
    def is_agent_file(self) -> bool:
        """Whether the keys of this Markdown file give ``kind: Agent``. Druks can refuse one."""
        # A byte order mark hides the first line from the check, which says so.
        text = (self.text or "").removeprefix("\ufeff").replace("\r\n", "\n")
        keys = text.partition("\n---\n")[0]
        return text.startswith("---\n") and bool(
            re.search(r"""^kind:[ \t]+["']?Agent\b""", keys, re.MULTILINE)
        )

    def _parse(self) -> None:
        """Set what the text declares, or its problems."""
        try:
            self.manifest = check.parse_file(self.path, self.text)
        except ManifestError as error:
            self.problems = str(error).splitlines()

    def find_loaded(self, catalog: Catalog) -> None:
        """Set ``loaded`` to the workflow or the watcher of this name that the worker runs."""
        loaded = catalog.get_file(self.name)
        if loaded and self.kind == loaded.kind:
            self.loaded = loaded

    @classmethod
    async def read_all(cls, session: AsyncSession, catalog: Catalog) -> list[Self]:
        """Each YAML file of the current release by file name, then each watcher of it that
        comes with a service."""
        release = await FileSet.current(session)
        sources = [source for source in release.files if source.kind != "Agent"]
        files = await asyncio.to_thread(lambda: [cls.of_source(source) for source in sources])
        for file in files:
            file.find_loaded(catalog)
        return sorted(files, key=lambda file: not file.file_name)

    @classmethod
    async def check_all(cls, session: AsyncSession, catalog: Catalog) -> list[Self]:
        """The files of ``read_all``, checked together and compared with what the worker
        runs. Then each workflow and each watcher that it runs until its next start although
        the release no longer has the file.

        The files passed when someone installed them. A later change of druks.toml can take
        away what one of them names, and then the next start refuses it."""
        files = await cls.read_all(session, catalog)
        if all(file.manifest for file in files):
            problems = await cls.check_names(files)
            for file in files:
                file.problems = problems[file.path]
        manifests = {file.name: file.manifest for file in files if file.manifest}
        for file in files:
            file.compare(manifests, catalog)
        names = {file.name for file in files if file.loaded}
        for kind in catalog.workflows:
            loaded = catalog.get_file(kind)
            # A class of Python has no manifest file.
            if loaded and loaded.name not in names:
                files.append(
                    cls(kind=loaded.kind, name=loaded.name, loaded=loaded, state=FileState.REMOVED)
                )
        return files

    @classmethod
    async def check_names(cls, files: list[Self]) -> dict[Path, list[str]]:
        """The problems that ``files`` have together: a name that is taken, or that points to
        nothing."""
        manifests = {file.path: file.manifest for file in files}
        refusals = check.register_named_services(manifests)
        if not refusals:
            installation = check.Installation(manifests, lint=False)
            refusals = await asyncio.to_thread(installation.list_refusals)
        problems = defaultdict(list)
        for refusal in refusals:
            path, _, problem = refusal.partition(": ")
            problems[Path(path)].append(problem)
        return problems

    def compare(self, manifests: dict[str, spec.Manifest], catalog: Catalog) -> None:
        """Set ``state``, from what the worker runs and what the file declares now.
        ``manifests`` holds each file by name."""
        if self.loaded and self.manifest:
            named = [
                manifests[name] for name in self.manifest.list_named_files() if name in manifests
            ]
            step_files = {manifest.name: manifest for manifest in named if manifest.kind == "Step"}
            digest = catalog.workflows[self.name].digest
            is_same = self.manifest.get_fingerprint(step_files) == digest
            self.state = FileState.LOADED if is_same else FileState.CHANGED
        elif self.loaded:
            self.state = FileState.CHANGED
        elif self.kind in ("Workflow", "Watcher"):
            self.state = FileState.NEW

    @classmethod
    async def list_agent_files(cls, session: AsyncSession) -> list[Self]:
        """Each Agent file of the current release, by file name. Two files that name one agent
        both have a problem, because neither is the file of the agent."""
        release = await FileSet.current(session)
        files = [cls.of_source(source) for source in release.files if source.kind == "Agent"]
        manifests = {file.file_name: file.manifest for file in files if file.manifest}
        refusals = check.list_agents_of_two_files(manifests)
        for file in files:
            if refusal := refusals.get(file.file_name):
                file.problems = [refusal]
        return files

    @classmethod
    def get(cls, release: FileSet, file_name: str) -> Self:
        """The YAML file ``file_name`` of ``release``."""
        for source in release.own_files:
            if source.file_name == file_name and source.kind != "Agent":
                return cls.of_source(source)
        raise ObjectNotFound("Manifest file", {"name": file_name})

    @classmethod
    async def get_service_watcher(cls, session: AsyncSession, name: str) -> Self:
        """The file of the watcher ``name`` that comes with a service, while its service is on
        and no installed file replaces it."""
        for source in (await FileSet.current(session)).files:
            if source.name == name and source.origin != FOLDER:
                return cls.of_source(source)
        raise ObjectNotFound("Watcher", {"name": name})

    def list_step_files(self, release: FileSet) -> list[str]:
        """The name of each Step file of ``release`` that this Workflow file uses. Its other
        ``uses`` steps name a Workflow file."""
        names = {source.name for source in release.files if source.kind == "Step"}
        return sorted(names & self.shown_manifest.list_named_files())

    def list_replaced_watchers(self) -> list[str]:
        """The name of each watcher of a service that this file replaces.
        ``check.read_service_watchers`` decides, as when Druks starts."""
        kept_watchers = check.read_service_watchers({self.path: self.manifest})
        return [
            watcher.name
            for path, watcher in check.read_service_watchers({}).items()
            if path not in kept_watchers
        ]

    async def check_text(self, release: FileSet, text: str) -> Self:
        """This file with ``text`` in it, when ``text`` passes the check together with the
        other files of ``release``. Another file can keep a problem that it has in ``release``.
        A new file can be a Watcher file too, such as the copy of a watcher that comes with a
        service. The check is ``druks check manifest`` with no lint. It parses a script and
        runs none.

        Raise ``ManifestError`` with one line for each refusal. A line of ``text`` starts
        with its key, and a line of another file starts with the name of that file. The text
        keeps the kind and the name of its file, because a run has the name as its kind."""
        if self.kind and self.kind not in ("Workflow", "Step"):
            raise ManifestError(
                f"kind: Druks cannot edit a {self.kind} file here. Install the changed file with "
                "`druks apps install`."
            )
        # A new file gets its name from its text, which nobody read yet.
        given = Path(self.file_name or "new")
        before = {path: text for path, text in release.texts.items() if path.suffix == ".yaml"}
        texts = {path: text for path, text in before.items() if path.name != self.file_name}
        try:
            right, _ = await asyncio.to_thread(
                check.check_change, texts | {given: text}, before, edited=given
            )
        except ManifestError as error:
            lines = [line.removeprefix(f"{given}: ") for line in str(error).splitlines()]
            raise ManifestError("\n".join(lines)) from error
        manifest = right[given]
        kinds = ("Workflow", "Step") if self.path else ("Workflow", "Step", "Watcher")
        if manifest.kind not in kinds:
            raise ManifestError(
                f"kind: Write a {' or '.join(kinds)} file. Install other files with "
                "`druks apps install`."
            )
        if self.kind and manifest.kind != self.kind:
            raise ManifestError(
                f"kind: The file {self.file_name} has the kind '{self.kind}'. Keep this kind."
            )
        if self.name and manifest.name != self.name:
            raise ManifestError(
                f"name: The file {self.file_name} holds the {manifest.kind.lower()} "
                f"'{self.name}'. Write 'name: {self.name}'."
            )
        return ManifestFile(
            path=self.path or Path(f"{manifest.name}.yaml"),
            text=text,
            kind=manifest.kind,
            name=manifest.name,
            manifest=manifest,
            changed_at=datetime.now(UTC),
        )

    def duplicate(self) -> Self:
        """A new file with the text of this Workflow file and another name. Each other
        character stays, so the comments and the order of the file stay too."""
        if self.kind != "Workflow":
            raise ManifestError("Select a Workflow file.")
        root = yaml.compose(self.text, Loader=check.UniqueKeyLoader)
        key, value = next(entry for entry in root.value if entry[0].value == "name")
        start = value.start_mark.index
        if start < key.end_mark.index:
            raise ManifestError("Write the value of 'name' here. Remove its alias.")
        name = f"{self.name}-copy"
        return ManifestFile(
            text=self.text[:start] + name + self.text[value.end_mark.index :],
            kind=self.kind,
            name=name,
            changed_at=self.changed_at,
        )

    def locate_problems(self, error: ManifestError) -> list[dict]:
        """Each refusal of ``error`` for the text of this file, with the path and the line of
        the key that it starts with. A refusal of YAML has the line that YAML names, and a
        refusal of a key that the file does not have, or of another file, has no line."""
        try:
            root = yaml.compose(self.text, Loader=check.UniqueKeyLoader)
        # ``compose`` goes one level deeper for each value inside another, so a text with
        # too many levels stops it.
        except (yaml.YAMLError, RecursionError):
            root = None
        problems = []
        for refusal in str(error).splitlines():
            # The line of a refusal of another file is not a line of this file.
            is_own = not OTHER_FILE.match(refusal)
            named = re.match(r"([\w.-]+): ", refusal) if is_own else None
            mark = re.match(r"line (\d+): ", refusal)
            line = int(mark.group(1)) if mark else None
            node = root if named else None
            for part in named.group(1).split(".") if node else []:
                if node.id == "mapping":
                    found = [(key, value) for key, value in node.value if key.value == part]
                else:
                    found = [
                        (item, item) for index, item in enumerate(node.value) if str(index) == part
                    ]
                if not found:
                    break
                key, node = found[0]
                line = key.start_mark.line + 1
                if node.id == "scalar":
                    break
            path = named.group(1) if named else None
            problems.append({"line": line, "path": path, "message": refusal})
        return problems

    @staticmethod
    async def _read_parent() -> FileSet:
        """The current release, after each change of it that did not commit yet. A save of an
        agent commits after it let the lock of the release go."""
        async with session_scope() as session:
            await Installation.lock(session)
            return await FileSet.current(session)

    async def _save(self, release: FileSet, text: str, editor: Account) -> Self:
        """Make the release that has this file with ``text``. The code of ``run`` in a new
        watcher runs inside Druks, where it can reach the database and the vault, so only an
        operator installs it."""
        try:
            file = await self.check_text(release, text)
            if not self.path and file.file_name in {each.file_name for each in release.own_files}:
                raise ManifestError(
                    f"name: There is a file {file.file_name} already, and Druks gives the file "
                    f"of the {file.kind.lower()} '{file.name}' that name. Give the "
                    f"{file.kind.lower()} another name."
                )
            if file.kind == "Watcher" and file.manifest.run:
                raise ManifestError(
                    "run: Druks cannot save a watcher with 'run' here. Write the watcher with "
                    "'call', or install it on the server."
                )
        except ManifestError as error:
            candidate = Candidate(release, release, MadeWith.API, editor.id)
            await candidate.refuse({self.file_name or "": str(error).splitlines()})
            raise
        files = release.put([file.source])
        await Candidate(release, files, MadeWith.API, editor.id).install()
        return file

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
        files = cls.read_folder(folder)
        if not files:
            return
        with suppress(CandidateRefusedError):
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
        cls, files: list[Self], parent: FileSet, made_with: MadeWith, *, is_whole: bool = False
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
        sources = cls.list_sources([file for file in files if file.path.name not in problems])
        candidate = Candidate(parent, parent.put(sources, is_whole=is_whole), made_with)
        if problems:
            raise await candidate.refuse(problems)
        return await candidate.install()

    @classmethod
    async def create(cls, text: str, editor: Account) -> Self:
        """Install ``text`` as the new file ``<name>.yaml``, when it passes ``check_text``.
        Raise ``ManifestError`` also when the file is a watcher with ``run``, or when there is
        a file of that name."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            return await cls()._save(release, text, editor)

    @classmethod
    async def update(cls, file_name: str, text: str, changed_at: datetime, editor: Account) -> None:
        """Replace the file ``file_name`` with ``text``, when it passes ``check_text``. Raise
        ``ManifestError`` when the file changed after ``changed_at``, the time that its reader
        got with it."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            file = cls.get(release, file_name)
            if file.changed_at != changed_at:
                raise ManifestError(
                    "The file changed after you opened it. Copy your text, open the file "
                    "again, and put your change in the new text."
                )
            await file._save(release, text, editor)

    @classmethod
    async def remove(cls, file_name: str, editor: Account) -> None:
        """Install the release without the file ``file_name``. Raise ``ManifestError`` when
        another file names its workflow."""
        async with lock(RELEASE_LOCK):
            release = await cls._read_parent()
            file = cls.get(release, file_name)
            if file.kind != "Workflow":
                raise ManifestError("kind: Delete only a Workflow file here.")
            others = [
                cls.of_source(source)
                for source in release.own_files
                if source.kind != "Agent" and source.file_name != file_name
            ]
            refusals = [
                f"{other.file_name} names this workflow. Remove the name from that file first."
                for other in others
                if other.manifest and file.name in other.manifest.list_named_files()
            ]
            if refusals:
                raise ManifestError("\n".join(refusals))
            files = release.drop(file.kind, file.name)
            await Candidate(release, files, MadeWith.API, editor.id).install()
