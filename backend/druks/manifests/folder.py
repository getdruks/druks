"""The files of the manifests folder, as the pages read and change them. Druks loads a file
only when it starts, so the folder can differ from what this process runs."""

import asyncio
import hashlib
import os
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import yaml

from druks import registry
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.settings import get_settings

from . import check, spec
from .constants import FOLDER_LOCK
from .enums import FileState
from .exceptions import ManifestError


@dataclass
class ManifestFile:
    """One manifest file, of any of the six types. ``manifest`` is what the file declares,
    and ``None`` when Druks cannot read the file. ``problems`` says why Druks refuses the
    file, one text for each problem.

    ``loaded`` is the manifest of this kind and name that this process runs. Druks runs a
    Workflow file and a Watcher file, so only these two have it, and only they have a
    ``state``.

    ``path`` is ``None`` for a new file with no name yet, and for a file that the folder no
    longer has."""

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

    @property
    def file_name(self) -> str | None:
        """The name of the file in the folder. It is ``None`` for a watcher that comes with a
        service, which no page changes."""
        if self.path and self.path.parent == get_settings().manifests_dir:
            return self.path.name
        return None

    @property
    def title(self) -> str:
        return spec.make_label(self.name or self.path.stem)

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        """What a page shows: what this process runs, or else what the file declares."""
        return self.loaded or self.manifest

    @property
    def text_hash(self) -> str | None:
        """The hash of the bytes of the file."""
        return hashlib.sha256(self.text.encode()).hexdigest() if self.text else None

    @classmethod
    def list_paths(cls) -> list[Path]:
        """The path of each YAML file of the folder, by file name."""
        paths = sorted(get_settings().manifests_dir.glob("*.yaml"))
        return [path for path in paths if path.is_file() and not path.is_symlink()]

    @classmethod
    async def read(cls, path: Path) -> Self:
        """The file at ``path``, with the problems that it has by itself."""
        file = cls(path=path)
        await asyncio.to_thread(file._parse)
        return file

    def _parse(self) -> None:
        """Read the file at ``path``, and set what it declares or its problems."""
        try:
            # The time comes first, so that a change during the read makes the save of it fail.
            self.changed_at = datetime.fromtimestamp(self.path.lstat().st_mtime, UTC)
            if self.path.is_symlink():
                raise ManifestError("This is a link to a file. Put the file itself in the folder.")
            self.text = check.read_file(self.path)
            self.manifest = check.parse_file(self.path, self.text)
        except ManifestError as error:
            self.problems = str(error).splitlines()
        except OSError as error:
            self.problems = [error.strerror]
        if self.manifest:
            self.kind, self.name = self.manifest.kind, self.manifest.name
        elif self.text:
            self.read_identity()

    def read_identity(self) -> None:
        """Set the ``kind`` and the ``name`` that the text gives, with no check of the text.
        Each stays ``None`` when the text does not give it."""
        text = self.text
        if self.path.suffix == ".md":
            # The keys of an Agent file end at its second line of three hyphens.
            text = text.replace("\r\n", "\n").partition("\n---\n")[0]
        try:
            root = yaml.compose(text, Loader=check.UniqueKeyLoader)
        except (RecursionError, yaml.YAMLError):
            # The two keys are at the top of a file, so a problem below them does not hide them.
            fields = dict(re.findall(r"""^(kind|name):[ \t]+["']?([\w-]+)""", text, re.MULTILINE))
        else:
            fields = {}
            if root and root.id == "mapping":
                for key, value in root.value:
                    if key.value in ("kind", "name") and value.id == "scalar":
                        fields[key.value] = value.value
        self.kind, self.name = fields.get("kind"), fields.get("name")

    def find_loaded(self) -> None:
        """Set ``loaded`` to the workflow or the watcher of this name that this process runs."""
        # A broken file can hide its kind and its name. Druks gives a new file the name of its
        # workflow, so the name of the file then tells which one it is.
        workflow = registry.workflow_registry.get(self.name or self.path.stem)
        loaded = workflow and (workflow.manifest or workflow.watcher)
        if loaded and self.kind in (None, loaded.kind):
            self.kind, self.name, self.loaded = loaded.kind, loaded.name, loaded

    @classmethod
    async def read_all(cls) -> list[Self]:
        """Each YAML file of the folder by file name, then each watcher that comes with a
        service and that no file of the folder replaces. A file that Druks cannot read
        replaces a watcher too."""
        files = [await cls.read(path) for path in cls.list_paths()]
        for file in files:
            file.find_loaded()
        names = {file.name for file in files}
        manifests = {
            file.path: file.manifest or file.loaded for file in files if file.shown_manifest
        }
        check.register_named_services(manifests)
        for path, watcher in check.read_service_watchers(manifests).items():
            if watcher.name not in names:
                file = await cls.read(path)
                file.find_loaded()
                files.append(file)
        return files

    @classmethod
    async def check_all(cls) -> list[Self]:
        """The files of ``read_all``, checked together and compared with what this process
        runs. Then each workflow and each watcher that it runs until its next start although
        the folder no longer has the file.

        As the start does, this checks the names only when Druks can read each file, because
        a name can point to a file that it cannot read."""
        files = await cls.read_all()
        if all(file.manifest for file in files):
            problems = await cls.check_names(files)
            for file in files:
                file.problems = problems[file.path]
        manifests = {file.name: file.manifest for file in files if file.manifest}
        for file in files:
            file.compare(manifests)
        names = {file.name for file in files if file.loaded}
        for workflow in registry.workflow_registry.all():
            loaded = workflow.manifest or workflow.watcher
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
            # No page shows a path of the server.
            problem = problem.replace(f"{get_settings().manifests_dir}/", "")
            problems[Path(path)].append(problem)
        return problems

    def compare(self, manifests: dict[str, spec.Manifest]) -> None:
        """Set ``state``, from what this process runs and what the file declares now.
        ``manifests`` holds each file that Druks can read, by name."""
        if self.loaded and self.manifest:
            names = self.manifest.list_named_files()
            if names - manifests.keys():
                # Nothing says what changed in a file that Druks cannot read, so the comparison
                # leaves out the files that this one names.
                is_same = self.manifest.get_fingerprint({}) == self.loaded.get_fingerprint({})
            else:
                named = [manifests[name] for name in names]
                step_files = {
                    manifest.name: manifest for manifest in named if manifest.kind == "Step"
                }
                fingerprint = registry.workflow_registry.get(self.name)._fingerprint
                is_same = self.manifest.get_fingerprint(step_files) == fingerprint
            self.state = FileState.LOADED if is_same else FileState.CHANGED
        elif self.loaded:
            self.state = FileState.CHANGED
        elif self.kind in ("Workflow", "Watcher"):
            self.state = FileState.NEW

    @classmethod
    async def list_agent_files(cls, loaded_file_names: set[str]) -> list[Self]:
        """Each Agent file of the folder, by file name. A Markdown file is an Agent file when
        its keys give ``kind: Agent``. A file of ``loaded_file_names`` is the file of an agent,
        so it is an Agent file also when Druks cannot read it. Two files that name one agent
        both have a problem, because neither is the file of the agent."""
        files = []
        for path in sorted(get_settings().manifests_dir.glob("*.md")):
            file = await cls.read(path)
            has_agent = file.kind == "Agent" and file.text.startswith(("---\n", "---\r\n"))
            if has_agent or path.name in loaded_file_names:
                file.kind = "Agent"
                files.append(file)
        manifests = {file.path.name: file.manifest for file in files if file.manifest}
        refusals = check.list_agents_of_two_files(manifests)
        for file in files:
            if refusal := refusals.get(file.path.name):
                file.problems = [refusal]
        return files

    @classmethod
    async def get(cls, file_name: str) -> Self:
        """The file ``file_name`` of the folder. The name comes from a browser, so it only
        picks a file that the folder has. Raise ``ManifestError`` when the file is no text,
        because nothing then says which kind of file a save or a delete changes."""
        for path in cls.list_paths():
            if path.name == file_name:
                file = await cls.read(path)
                # ast-grep-ignore: truthiness -- An empty file has a text.
                if file.text is None:
                    raise ManifestError("\n".join(file.problems))
                return file
        raise ObjectNotFound("Manifest file", {"name": file_name})

    @classmethod
    async def get_service_watcher(cls, name: str) -> Self:
        """The file of the watcher ``name`` that comes with a service, while its service is on
        and no file of the folder replaces it."""
        for file in await cls.read_all():
            if file.name == name and not file.file_name:
                return file
        raise ObjectNotFound("Watcher", {"name": name})

    async def list_step_files(self) -> list[str]:
        """The name of each Step file that this Workflow file uses. Its other ``uses`` steps
        name a Workflow file."""
        files = [await ManifestFile.read(path) for path in self.list_paths()]
        names = {file.name for file in files if file.kind == "Step"}
        return sorted(names & self.shown_manifest.list_named_files())

    def names_workflow(self, name: str) -> bool:
        """Whether this file names the Workflow file ``name``. When Druks cannot read the file,
        the name anywhere in it is enough, because the name can be in a key with a problem."""
        if self.manifest:
            return name in self.manifest.list_named_files()
        text = self.path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text))

    def list_replaced_watchers(self) -> list[str]:
        """The name of each watcher of a service that this file replaces in the folder.
        ``check.read_service_watchers`` decides, as when Druks starts."""
        kept_watchers = check.read_service_watchers({self.path: self.manifest})
        return [
            watcher.name
            for path, watcher in check.read_service_watchers({}).items()
            if path not in kept_watchers
        ]

    async def check_text(self, text: str) -> Self:
        """This file with ``text`` in it, when ``text`` passes the check together with the
        other files of the folder. A new file can be a Watcher file too, such as the copy of a
        watcher that comes with a service. The check is ``druks check manifest`` with no lint.
        It parses a script and runs none.

        Raise ``ManifestError`` with one line for each refusal. A line of ``text`` starts
        with its key, and a line of another file starts with the path of that file. The text
        keeps the kind and the name of its file, because a run has the name as its kind."""
        folder = get_settings().manifests_dir
        if self.kind and self.kind not in ("Workflow", "Step"):
            raise ManifestError(
                f"kind: Druks cannot edit a {self.kind} file here. Change it on the server."
            )
        with tempfile.TemporaryDirectory() as staging:
            # The check reads a given file in place of the installed file of its name. The
            # name of a new file has no ``.yaml``, so it is in place of no installed file.
            given = Path(staging) / (self.file_name or "new")
            given.write_text(text, encoding="utf-8")
            try:
                # A new installation has no folder until its first workflow is saved.
                installed = folder if folder.is_dir() else None
                checked = await asyncio.to_thread(check.check_manifests, [given], installed)
            except ManifestError as error:
                raise ManifestError(str(error).replace(f"{given}: ", "")) from error
        manifest = checked[given]
        kinds = ("Workflow", "Step") if self.path else ("Workflow", "Step", "Watcher")
        if manifest.kind not in kinds:
            raise ManifestError(
                f"kind: Write a {' or '.join(kinds)} file. Install other files on the server."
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
            path=self.path or folder / f"{manifest.name}.yaml",
            text=text,
            kind=manifest.kind,
            name=manifest.name,
            manifest=manifest,
        )

    def duplicate(self) -> Self:
        """A new file with the text of this Workflow file and another name. Each other
        character stays, so the comments and the order of the file stay too."""
        if self.kind != "Workflow" or not self.name:
            raise ManifestError("Select a Workflow file with a name.")
        try:
            root = yaml.compose(self.text, Loader=check.UniqueKeyLoader)
        except (yaml.YAMLError, RecursionError) as error:
            raise ManifestError("Fix the YAML before you duplicate the workflow.") from error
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
        folder = f"{get_settings().manifests_dir}/"
        for refusal in str(error).splitlines():
            named = re.match(r"([\w.-]+): ", refusal)
            mark = re.match(r"line (\d+): ", refusal)
            # A refusal of another file of the folder starts with its path, and its line is
            # not a line of this file.
            is_own = not refusal.startswith(folder)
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
            path = named.group(1) if named and is_own else None
            problems.append({"line": line, "path": path, "message": refusal.removeprefix(folder)})
        return problems

    async def write(self) -> None:
        """Put the text in the file in one step, so that a crash leaves the old file or the new
        file, and never a part of one. The partial file is in the folder of the file, because
        a rename is one step only on one filesystem. Its name does not end in ``.yaml``, so no
        check reads it. The caller holds the lock of the folder."""
        partial = self.path.with_name(f"{self.path.name}.tmp")
        with partial.open("w", encoding="utf-8") as file:
            file.write(self.text)
            file.flush()
            await asyncio.to_thread(os.fsync, file.fileno())
        os.replace(partial, self.path)

    @classmethod
    async def create(cls, text: str) -> Self:
        """Put ``text`` in the folder as the new file ``<name>.yaml``, when it passes
        ``check_text``. Raise ``ManifestError`` also when the file is a watcher with ``run``, or
        when the folder has a file of that name. The code of ``run`` runs inside Druks, where
        it can reach the database and the vault, so only an operator installs it."""
        async with lock(FOLDER_LOCK):
            file = await cls().check_text(text)
            if file.kind == "Watcher" and file.manifest.run:
                raise ManifestError(
                    "run: Druks cannot save a watcher with 'run' here. Write the watcher with "
                    "'call', or install it on the server."
                )
            if file.path.exists():
                raise ManifestError(
                    f"name: The folder has a file {file.file_name} already, and Druks gives "
                    f"the file of the {file.kind.lower()} '{file.name}' that name. Give "
                    f"the {file.kind.lower()} another name, or remove {file.file_name} from the "
                    "folder."
                )
            await file.write()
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
            changed = await file.check_text(text)
            await changed.write()

    @classmethod
    async def remove(cls, file_name: str) -> None:
        """Remove the file ``file_name`` from the folder. Raise ``ManifestError`` when another
        file names its workflow. A file that Druks cannot read goes also then, because an admin
        can save no other file while the folder has it."""
        async with lock(FOLDER_LOCK):
            file = await cls.get(file_name)
            if file.kind and file.kind != "Workflow":
                raise ManifestError("kind: Delete only a Workflow file here.")
            others = [await cls.read(path) for path in cls.list_paths() if path != file.path]
            # When two files have the name, the workflow stays.
            is_last = file.name not in {other.name for other in others}
            if file.manifest and is_last:
                refusals = [
                    f"{other.file_name} names this workflow. Remove the name from that file first."
                    for other in others
                    if other.names_workflow(file.name)
                ]
                if refusals:
                    raise ManifestError("\n".join(refusals))
            file.path.unlink()
