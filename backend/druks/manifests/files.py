"""One manifest file: how Druks reads it, and what a page may do with it. A class for each
type of file holds what differs. The check of the files together is in ``check``, and the
folder that holds them is in ``folder``."""

import asyncio
import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, Self

import pydantic
import yaml

from druks import registry
from druks.settings import get_settings

from . import spec
from .enums import FileState
from .exceptions import ManifestError, Refusal


class UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys of one mapping and says nothing, so the
    author loses the first one. This loader refuses the second key."""

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in keys:
                raise yaml.constructor.ConstructorError(
                    problem=f"The key '{key}' is here twice. Keep one of them.",
                    problem_mark=key_node.start_mark,
                )
            keys.append(key)
        return super().construct_mapping(node, deep)


@dataclass
class ManifestFile:
    """One manifest file. ``manifest`` is what the file declares, and ``None`` when Druks
    cannot read the file. ``refusals`` says why Druks refuses the file, and no refusal names
    the file itself.

    ``load`` and ``from_text`` make a file of the class that its text asks for. This class
    itself is a file that is no text, or a file of a type that the format does not have. A
    page changes no such file. ``type_name`` is the type that the text gives, such as
    ``Workflow``.

    ``path`` is ``None`` for a new file with no name yet, and for a file that the folder no
    longer has."""

    # The end of the name of each file of this form.
    suffix: ClassVar[str] = ".yaml"
    # What a page may do with a file of this class.
    can_create: ClassVar[bool] = False
    can_edit: ClassVar[bool] = False
    can_remove: ClassVar[bool] = False
    # Whether a step of a workflow can name the file in ``uses``.
    can_be_used: ClassVar[bool] = False
    # Whether no other file of an installation can have the name of the file.
    shares_names: ClassVar[bool] = True

    path: Path | None = None
    # None for a file that is no UTF-8 text.
    text: str | None = None
    type_name: str | None = None
    name: str | None = None
    manifest: spec.Manifest | None = None
    refusals: list[Refusal] = field(default_factory=list)
    changed_at: datetime | None = None

    @classmethod
    def list_paths(cls, folder: Path, *, follows_links: bool) -> list[Path]:
        """The path of each file of this form in ``folder``, by file name. A start follows a
        link, so it takes each path. A page takes only a file that is in the folder itself:
        with no ``follows_links``, a link is not in the list."""
        paths = sorted(folder.glob(f"*{cls.suffix}"))
        if follows_links:
            return paths
        return [path for path in paths if path.is_file() and not path.is_symlink()]

    @classmethod
    def load(cls, path: Path, *, follows_links: bool) -> "ManifestFile":
        """The file at ``path``, with what it declares or the refusals that it has by itself.
        The path and the text choose the class of the file, and not the class of this call.
        With no ``follows_links``, a link is a refusal."""
        changed_at = None
        try:
            # The time comes first, so that a change during the read makes the save of it fail.
            changed_at = datetime.fromtimestamp(path.lstat().st_mtime, UTC)
            if path.is_symlink() and not follows_links:
                refusal = Refusal("This is a link to a file. Put the file itself in the folder.")
            else:
                text = path.read_bytes().decode()
                return cls.from_text(text, path=path, changed_at=changed_at)
        except OSError as error:
            refusal = Refusal(error.strerror)
        except UnicodeDecodeError:
            refusal = Refusal("The file is not UTF-8 text. Save it as UTF-8.")
        return cls.get_form(path)(path=path, refusals=[refusal], changed_at=changed_at)

    @classmethod
    async def read(cls, path: Path, *, follows_links: bool) -> "ManifestFile":
        """The file of ``load``, for a caller in the event loop."""
        return await asyncio.to_thread(cls.load, path, follows_links=follows_links)

    @classmethod
    def from_text(
        cls, text: str, *, path: Path | None = None, changed_at: datetime | None = None
    ) -> "ManifestFile":
        """The file at ``path`` with ``text`` in it, of the class that the text asks for. With
        no ``path``, this class reads the text."""
        form = cls.get_form(path) if path else cls
        manifest = None
        refusals = []
        try:
            manifest = form.parse(text)
            type_name, name = manifest.kind, manifest.name
        except ManifestError as error:
            refusals = error.refusals
            type_name, name = form.read_identity(text)
        return form.get_class(type_name)(
            path=path,
            text=text,
            type_name=type_name,
            name=name,
            manifest=manifest,
            refusals=refusals,
            changed_at=changed_at,
        )

    @staticmethod
    def get_form(path: Path) -> type["ManifestFile"]:
        """The class that reads the text of the file at ``path``: an Agent file is Markdown, and
        each other file is YAML."""
        return AgentFile if path.suffix == AgentFile.suffix else ManifestFile

    @classmethod
    def get_class(cls, type_name: str | None) -> type["ManifestFile"]:
        """The class of a file of this form whose text gives ``type_name``."""
        if not type_name:
            return UntypedFile
        return FILE_CLASSES.get(type_name, ManifestFile)

    @classmethod
    def parse(cls, text: str) -> spec.Manifest:
        """What ``text`` declares. Raise ``ManifestError`` with each refusal of the text by
        itself."""
        try:
            return cls.validate(text.replace("\r\n", "\n"))
        except pydantic.ValidationError as error:
            raise ManifestError(refusals=cls.list_shape_refusals(error)) from error
        except RecursionError as error:
            raise ManifestError(
                "The file holds too many values inside each other. Write it with fewer levels."
            ) from error
        except yaml.MarkedYAMLError as error:
            line = error.problem_mark.line + 1
            refusals = Refusal.list_lines(error.problem, line=line)
            raise ManifestError(refusals=refusals) from error
        # YAML raises a plain ValueError for a date that does not exist, such as 2026-13-01.
        except (yaml.YAMLError, ValueError) as error:
            reason = " ".join(str(error).split())
            raise ManifestError(reason.replace(' in "<unicode string>",', " at")) from error

    @classmethod
    def validate(cls, text: str) -> spec.Manifest:
        """What ``text`` declares, or else the error of YAML or of pydantic."""
        return spec.MANIFEST.validate_python(yaml.load(text, Loader=UniqueKeyLoader))

    @classmethod
    def list_shape_refusals(cls, error: pydantic.ValidationError) -> list[Refusal]:
        """Each refusal of a text with the wrong shape: the key, and the reason."""
        refusals = []
        for problem in error.errors():
            if problem["loc"]:
                # The first place of a problem inside a file is its kind, which is not a key
                # of the file.
                refusals += cls._list_problem_refusals(problem, problem["loc"][1:])
            else:
                refusals.append(
                    Refusal("Write App, Workflow, Step, Service or Watcher.", key="kind")
                )
        return refusals

    @staticmethod
    def _list_problem_refusals(problem: dict, places: tuple) -> list[Refusal]:
        """The refusals of ``problem``, which pydantic found at ``places``."""
        reason = problem["msg"]
        if problem["type"] == "extra_forbidden":
            reason = (
                f"The format has no key '{problem['loc'][-1]}' here. Remove the key, or "
                "correct its name."
            )
        return Refusal.list_lines(reason, key=".".join(map(str, places)))

    @staticmethod
    def compose(text: str) -> yaml.Node | None:
        """The YAML nodes of ``text``, and ``None`` when YAML cannot read it. YAML goes one
        level deeper for each value inside another, so a text with too many levels stops it."""
        try:
            return yaml.compose(text, Loader=UniqueKeyLoader)
        except (RecursionError, yaml.YAMLError):
            return None

    @classmethod
    def read_identity(cls, text: str) -> tuple[str | None, str | None]:
        """The ``kind`` and the ``name`` that ``text`` gives, with no check of the text. Each is
        ``None`` when the text does not give it."""
        root = cls.compose(text)
        if not root:
            # The two keys are at the top of a file, so a problem below them does not hide them.
            fields = dict(re.findall(r"""^(kind|name):[ \t]+["']?([\w-]+)""", text, re.MULTILINE))
        elif root.id == "mapping":
            fields = {
                key.value: value.value
                for key, value in root.value
                if key.value in ("kind", "name") and value.id == "scalar"
            }
        else:
            fields = {}
        return fields.get("kind"), fields.get("name")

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
    def problems(self) -> list[str]:
        """The text of each refusal for a page."""
        return [refusal.page_text for refusal in self.refusals]

    @property
    def joint_refusals(self) -> list[Refusal]:
        """``refusals`` for a list with those of other files, where each one names its file."""
        return [replace(refusal, path=self.path) for refusal in self.refusals]

    def drop_own_path(self, joint: list[Refusal]) -> list[Refusal]:
        """``joint``, the refusals of files that Druks checked together, for the reader of this
        file: only a refusal of another file names its file."""
        return [
            replace(refusal, path=None) if refusal.path == self.path else refusal
            for refusal in joint
        ]

    def add_refusals(self, joint: list[Refusal]) -> None:
        """Add to ``refusals`` each one of ``joint`` that is of this file."""
        self.refusals += [refusal for refusal in self.drop_own_path(joint) if not refusal.path]

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        """What a page shows."""
        return self.manifest

    @property
    def next_manifest(self) -> spec.Manifest | None:
        """What Druks reads in this file at its next start."""
        return self.manifest

    @property
    def run_kinds(self) -> list[str]:
        """The kind of each run that this file declares."""
        return list(self.manifest.list_workflows())

    @property
    def typed_entries(self) -> list[spec.Entry]:
        """The entries of this file whose type can be a service, without those of its
        workflows."""
        return []

    @property
    def service_names(self) -> list[str]:
        """The names of this file that start with the slug of a service, such as
        ``gmail.read``, without those of its workflows."""
        return []

    def get_map_fields(self, manifests: spec.ManifestSet) -> dict:
        """What the Map shows only of a file of this class. ``manifests`` holds each file that
        Druks can read."""
        return {}

    def with_loaded(self, running: dict[str, spec.Manifest]) -> "ManifestFile":
        """This file as the workflow or the watcher of its name in ``running``, the manifests
        that this process runs. It is this file itself when none of them has its type and
        name.

        A broken file can hide its type and its name. Druks gives a new file the name of its
        workflow, so the name of the file then tells which one it is."""
        loaded = running.get(self.name or self.path.stem)
        if not loaded:
            return self
        file_class = self.get_class(loaded.kind)
        # ast-grep-ignore: rule-2 -- An empty ``kind`` is a wrong type, and not a hidden one.
        if self.type_name is not None and type(self) is not file_class:
            return self
        fields = {"type_name": loaded.kind, "name": loaded.name, "loaded": loaded}
        return file_class(**vars(self) | fields)

    def names_workflow(self, name: str) -> bool:
        """Whether this file names the Workflow file ``name``. When Druks cannot read the file,
        the name anywhere in it is enough, because the name can be in a key with a problem."""
        if self.manifest:
            return name in self.manifest.list_named_files()
        text = self.text or self.path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text))

    def list_step_files(self, step_names: set[str]) -> list[str]:
        """The name of each Step file that this file uses, out of ``step_names``, the names of
        the Step files of the folder."""
        return []

    def check_replacement(self, new: "ManifestFile") -> None:
        """Raise ``ManifestError`` when a page cannot put ``new`` in the place of this file. A
        new file can be a Watcher file too, such as the copy of a watcher that comes with a
        service. A file keeps its type and its name, because a run has the name as its kind."""
        allowed = [
            type_name
            for type_name, file_class in FILE_CLASSES.items()
            if (file_class.can_edit if self.path else file_class.can_create)
        ]
        if new.type_name not in allowed:
            raise ManifestError(
                f"Write a {' or '.join(allowed)} file. Install other files on the server.",
                key="kind",
            )
        if self.type_name and new.type_name != self.type_name:
            raise ManifestError(
                f"The file {self.file_name} has the kind '{self.type_name}'. Keep this kind.",
                key="kind",
            )
        if self.name and new.name != self.name:
            raise ManifestError(
                f"The file {self.file_name} holds the {new.type_name.lower()} '{self.name}'. "
                f"Write 'name: {self.name}'.",
                key="name",
            )

    def check_creation(self) -> None:
        """Raise ``ManifestError`` when a page cannot put this new file in the folder, although
        its text passes the check."""
        if self.path.exists():
            type_name = self.type_name.lower()
            raise ManifestError(
                f"The folder has a file {self.file_name} already, and Druks gives the file "
                f"of the {type_name} '{self.name}' that name. Give the {type_name} another "
                f"name, or remove {self.file_name} from the folder.",
                key="name",
            )

    def duplicate(self) -> Self:
        """A new file with the text of this file and another name."""
        raise ManifestError("Select a Workflow file with a name.")

    def locate(self, refusals: list[Refusal]) -> list[dict]:
        """Each of ``refusals`` for the editor of this text, with its key and the line of that
        key. A refusal of YAML has the line that YAML names. A refusal of a key that the text
        does not have has no line, and a refusal of another file has no key and no line."""
        root = self.compose(self.text)
        problems = []
        for refusal in refusals:
            key = line = None
            if not refusal.path:
                key = refusal.key or None
                line = refusal.line or self._find_line(root, refusal.key)
            problems.append({"path": key, "line": line, "message": refusal.page_text})
        return problems

    @staticmethod
    def _find_line(root: yaml.Node | None, key: str) -> int | None:
        """The line of ``key`` below ``root``, or the line of the last part of it that the text
        has."""
        line = None
        node = root
        for part in key.split(".") if root and key else []:
            if node.id == "mapping":
                found = [(name, value) for name, value in node.value if name.value == part]
            elif node.id == "sequence":
                found = [(one, one) for index, one in enumerate(node.value) if str(index) == part]
            else:
                found = []
            if not found:
                break
            name, node = found[0]
            line = name.start_mark.line + 1
        return line

    def write(self) -> None:
        """Put the text in the file in one step, so that a reader finds the old text or the new
        text, and never a part of one. The partial file is in the folder of the file, because
        a rename is one step only on one filesystem. Its name does not end in ``.yaml``, so no
        check reads it. The caller holds the lock of the folder."""
        partial = self.path.with_name(f"{self.path.name}.tmp")
        partial.write_text(self.text, encoding="utf-8")
        partial.replace(self.path)


@dataclass
class UntypedFile(ManifestFile):
    """A file whose text gives no type, and a new file that has no text yet. An admin can put
    another text in it or remove it, to repair the folder."""

    can_edit: ClassVar[bool] = True
    can_remove: ClassVar[bool] = True


@dataclass
class AgentFile(ManifestFile):
    """A Markdown file that declares an agent. Its keys are above the second line of three
    hyphens, and the instructions are all the text below it."""

    suffix: ClassVar[str] = ".md"
    # An agent can have the name of a workflow.
    shares_names: ClassVar[bool] = False

    def __post_init__(self) -> None:
        # The folder takes a Markdown file for an Agent file also when its text gives no type.
        self.type_name = "Agent"

    @classmethod
    def get_class(cls, type_name: str | None) -> type[ManifestFile]:
        return AgentFile

    @staticmethod
    def split(text: str) -> tuple[str, str, str]:
        """The keys of ``text``, the line that ends them, and the text below it. The last two
        are empty when no line ends the keys."""
        return text.replace("\r\n", "\n").partition("\n---\n")

    @classmethod
    def validate(cls, text: str) -> spec.Agent:
        keys, end, instructions = cls.split(f"{text}\n")
        if not (text.startswith("---\n") and end):
            raise ManifestError(
                "Start and end the keys of the Agent file with a line of three hyphens."
            )
        fields = yaml.load(keys, Loader=UniqueKeyLoader)
        match fields:
            case {"instructions": _}:
                raise ManifestError(
                    "Write the instructions below the second line of three hyphens."
                )
            case dict():
                fields["instructions"] = instructions.removeprefix("\n").rstrip("\n")
        return spec.Agent.model_validate(fields)

    @classmethod
    def list_shape_refusals(cls, error: pydantic.ValidationError) -> list[Refusal]:
        """Druks reads an Agent file as one kind, so the places of a problem do not start with
        the kind."""
        return [
            refusal
            for problem in error.errors()
            for refusal in cls._list_problem_refusals(problem, problem["loc"])
        ]

    @classmethod
    def read_identity(cls, text: str) -> tuple[str | None, str | None]:
        return super().read_identity(cls.split(text)[0])

    @staticmethod
    def list_double_refusals(files: Iterable["AgentFile"]) -> list[Refusal]:
        """A refusal for each of ``files`` whose agent another one names too, because neither
        of the two is the file of the agent."""
        paths_by_slug = defaultdict(list)
        for file in files:
            if file.manifest:
                paths_by_slug[file.manifest.name].append(file.path)
        return [
            Refusal(
                f"More than one file names the agent '{slug}': {', '.join(map(str, paths))}. Keep "
                "only one file.",
                path=path,
            )
            for slug, paths in paths_by_slug.items()
            if len(paths) > 1
            for path in paths
        ]

    @property
    def declares_agent(self) -> bool:
        """Whether the text says that this is an Agent file: its keys give ``kind: Agent``. A
        Markdown file can hold any other text."""
        if self.manifest:
            return True
        text = self.text or ""
        return text.startswith(("---\n", "---\r\n")) and self.read_identity(text)[0] == "Agent"

    @property
    def text_hash(self) -> str | None:
        """The hash of the bytes of the file."""
        return hashlib.sha256(self.text.encode()).hexdigest() if self.text else None


@dataclass
class AppFile(ManifestFile):
    """A file that declares an app. Only an operator changes it, on the server."""

    @property
    def typed_entries(self) -> list[spec.Entry]:
        return [field for record in self.manifest.records for field in record.fields]

    def get_map_fields(self, manifests: spec.ManifestSet) -> dict:
        return {
            "title": self.manifest.name.replace("_", " ").title(),
            "icon": self.manifest.icon,
            "records": {
                record.name: [field.name for field in record.fields]
                for record in self.manifest.records
            },
        }


@dataclass
class RunnableFile(ManifestFile):
    """A file that Druks runs. ``loaded`` is the manifest of this type and name that this
    process runs, and ``state`` says how the file differs from it. Only the files that
    ``folder.ManifestFolder`` lists have the two."""

    loaded: spec.Manifest | None = None
    state: FileState | None = None

    @staticmethod
    def list_running() -> dict[str, spec.Manifest]:
        """The manifest of each Workflow file and each Watcher file that this process runs, by
        name."""
        manifests = [workflow.get_declaration() for workflow in registry.workflow_registry.all()]
        return {manifest.name: manifest for manifest in manifests if manifest}

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        """What a page shows: what this process runs, or else what the file declares."""
        return self.loaded or self.manifest

    @property
    def next_manifest(self) -> spec.Manifest | None:
        """What the file declares. A file that Druks cannot read does not say it, so what this
        process runs stands in for it."""
        return self.manifest or self.loaded

    def compare(self, manifests: spec.ManifestSet) -> None:
        """Set ``state``, from what this process runs and what the file declares now.
        ``manifests`` holds one file of each name that a file gives that Druks can read."""
        if self.loaded and self.manifest:
            names = {manifest.name for manifest in manifests.values()}
            if self.manifest.list_named_files() - names:
                # Nothing says what changed in a file that Druks cannot read, so the comparison
                # leaves out the files that this one names.
                is_same = self.manifest.get_fingerprint({}) == self.loaded.get_fingerprint({})
            else:
                fingerprint = registry.workflow_registry.get(self.name)._fingerprint
                is_same = self.manifest.get_fingerprint(manifests.steps) == fingerprint
            self.state = FileState.LOADED if is_same else FileState.CHANGED
        elif self.loaded:
            self.state = FileState.CHANGED
        else:
            self.state = FileState.NEW


@dataclass
class WorkflowFile(RunnableFile):
    """A file that declares one workflow."""

    can_create: ClassVar[bool] = True
    can_edit: ClassVar[bool] = True
    can_remove: ClassVar[bool] = True
    can_be_used: ClassVar[bool] = True

    def list_step_files(self, step_names: set[str]) -> list[str]:
        """Each other ``uses`` step of the file names a Workflow file."""
        return sorted(step_names & self.shown_manifest.list_named_files())

    def duplicate(self) -> Self:
        """Each character but the name stays, so the comments and the order of the file stay
        too."""
        if not self.name:
            return super().duplicate()
        root = self.compose(self.text)
        if not root:
            raise ManifestError("Fix the YAML before you duplicate the workflow.")
        key, value = next(entry for entry in root.value if entry[0].value == "name")
        start = value.start_mark.index
        if start < key.end_mark.index:
            raise ManifestError("Write the value of 'name' here. Remove its alias.")
        name = f"{self.name}-copy"
        text = self.text[:start] + name + self.text[value.end_mark.index :]
        return WorkflowFile(
            text=text, type_name=self.type_name, name=name, changed_at=self.changed_at
        )

    def get_map_fields(self, manifests: spec.ManifestSet) -> dict:
        return {
            "inputs": self.manifest.inputs,
            "outputs": manifests.list_typed_outputs(self.manifest),
        }


@dataclass
class StepFile(ManifestFile):
    """A file that declares a step for the workflows of other files."""

    can_create: ClassVar[bool] = True
    can_edit: ClassVar[bool] = True
    can_be_used: ClassVar[bool] = True

    @property
    def typed_entries(self) -> list[spec.Entry]:
        return self.manifest.inputs

    @property
    def service_names(self) -> list[str]:
        return [*self.manifest.access, *self.manifest.secrets]

    def get_map_fields(self, manifests: spec.ManifestSet) -> dict:
        return {"inputs": self.manifest.inputs, "outputs": self.manifest.outputs}


@dataclass
class ServiceFile(ManifestFile):
    """A file that declares a service. Only an operator changes it, on the server."""


@dataclass
class WatcherFile(RunnableFile):
    """A file that declares a watcher. A service can come with one, outside the folder."""

    can_create: ClassVar[bool] = True

    @property
    def run_kinds(self) -> list[str]:
        return [self.manifest.name]

    @property
    def service_names(self) -> list[str]:
        return [self.manifest.watches, *self.manifest.access]

    def get_map_fields(self, manifests: spec.ManifestSet) -> dict:
        return {
            "event": self.manifest.emits.name,
            "schedule": self.manifest.runs.on_schedule,
            "timezone": get_settings().timezone,
        }

    def is_replaced_in(self, manifests: spec.ManifestSet) -> bool:
        """Whether a file of ``manifests`` takes the place of this watcher of a service: it has
        the name or the event of the watcher."""
        names = {manifest.name for manifest in manifests.values()}
        return self.name in names or self.manifest.emits.name in manifests.watchers_by_event

    def check_creation(self) -> None:
        """The code of ``run`` runs inside Druks, where it can reach the database and the vault,
        so only an operator installs it."""
        if self.manifest.run:
            raise ManifestError(
                "Druks cannot save a watcher with 'run' here. Write the watcher with 'call', or "
                "install it on the server.",
                key="run",
            )
        super().check_creation()


# The class of a YAML file by the ``kind`` of its text, in the order in which a refusal lists
# them. An Agent file is Markdown, so ``kind: Agent`` in a YAML file is none of them.
FILE_CLASSES: dict[str, type[ManifestFile]] = {
    "App": AppFile,
    "Workflow": WorkflowFile,
    "Step": StepFile,
    "Service": ServiceFile,
    "Watcher": WatcherFile,
}
