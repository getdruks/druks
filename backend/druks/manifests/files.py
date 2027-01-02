import re
from collections import defaultdict
from collections.abc import Container, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Self

import pydantic
import yaml

from druks import registry
from druks.catalog import Catalog
from druks.catalog.files import FOLDER, SourceFile
from druks.settings import get_settings

from . import constants, spec
from .enums import FileState
from .exceptions import ManifestError, Refusal

if TYPE_CHECKING:
    pass


class UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys of one mapping and says nothing, so the
    author loses the first one."""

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


class ManifestSet(dict[Path, spec.Manifest]):
    """The manifest files of one installation by path. It reads no registry and no disk, so
    a service, an event, or an app that only Python defines is not in it.

    The ``records`` and ``instructions`` that its methods take are those of the file of the
    workflow, by name.

    Do not change a set after its first read, because each index is built once. For other
    files, build another set."""

    @cached_property
    def apps(self) -> dict[str, spec.App]:
        return self._list_by_name("App")

    @cached_property
    def workflows(self) -> dict[str, spec.Workflow]:
        """The Workflow files. ``list_workflows`` gives the workflows of App files too."""
        return self._list_by_name("Workflow")

    @cached_property
    def steps(self) -> dict[str, spec.Step]:
        return self._list_by_name("Step")

    @cached_property
    def services(self) -> dict[str, spec.Service]:
        return self._list_by_name("Service")

    def _list_by_name(self, kind: str) -> dict[str, spec.Manifest]:
        return {manifest.name: manifest for manifest in self.values() if manifest.kind == kind}

    @cached_property
    def watchers_by_event(self) -> dict[str, spec.Watcher]:
        watchers = {}
        for manifest in self.values():
            if manifest.kind == "Watcher":
                # The check refuses a second file of one event. Until then, the first counts.
                watchers.setdefault(manifest.emits.name, manifest)
        return watchers

    def list_workflows(self) -> dict[str, spec.WorkflowPart]:
        """Each workflow of the installation by its full name, as
        ``Manifest.list_workflows`` gives it."""
        return {
            name: workflow
            for manifest in self.values()
            for name, workflow in manifest.list_workflows().items()
        }

    def find_used(self, step: spec.WorkflowStep) -> spec.Step | spec.Workflow | None:
        """None when ``step`` has no ``uses``, or names no file."""
        return self.steps.get(step.uses) or self.workflows.get(step.uses)

    def has_agent(self, step: spec.WorkflowStep) -> bool:
        step_file = self.steps.get(step.uses)
        return bool(step.instruction or (step_file and step_file.prompt))

    def list_step_outputs(
        self, step: spec.WorkflowStep, instructions: dict[str, spec.Instruction]
    ) -> list[spec.Output]:
        """The outputs of ``step`` as the files write them, so one can have only a name."""
        givers = [step, instructions.get(step.instruction), self.find_used(step)]
        return [output for giver in filter(None, givers) for output in giver.outputs]

    def list_readable_names(
        self, workflow: spec.WorkflowPart, instructions: dict[str, spec.Instruction]
    ) -> list[set[str]]:
        """The names under ``workflow`` that each step can read, in the order of the steps,
        and then one set with what the workflow has after its last step."""
        names = constants.FACTS | {entry.name for entry in workflow.inputs}
        if workflow.can_request_changes:
            names.add("note")
        readable = [names]
        for step in workflow.steps:
            names = names | {output.name for output in self.list_step_outputs(step, instructions)}
            if step.ask:
                names.add("answers")
            readable.append(names)
        return readable

    def list_typed_values(
        self,
        workflow: spec.WorkflowPart,
        records: dict[str, spec.Record],
        instructions: dict[str, spec.Instruction],
    ) -> list[spec.Entry]:
        """The parts that can type an output of ``workflow`` that has only a name. The first
        part with the name counts, and a field of the record comes first."""
        givers = []
        if workflow.record:
            givers += records[workflow.record].fields
        givers += workflow.outputs
        for step in workflow.steps:
            givers += step.outputs
            if step.instruction in instructions:
                givers += instructions[step.instruction].outputs
            if step.uses in self.steps:
                givers += self.steps[step.uses].outputs
            if step.uses not in self.workflows:
                continue
            outputs = self.list_typed_outputs(self.workflows[step.uses])
            if step.for_each:
                # The step gives a list of each output, and one joined list of an output
                # that has ``many`` itself. ``maxItems`` limits the list of one called
                # workflow, so the list of the step has no limit.
                outputs = [
                    output.model_copy(update={"many": True, "max_items": None})
                    for output in outputs
                ]
            givers += outputs
        return [giver for giver in givers if giver.is_typed]

    def list_typed_outputs(self, workflow: spec.Workflow) -> list[spec.Entry]:
        """Each output of the Workflow file ``workflow`` as the part that gives its type, or
        the output itself when no part does."""
        # A file that calls itself through other files would be read with no end. Each file
        # is read once on the way down.
        others = ManifestSet(
            {
                path: manifest
                for path, manifest in self.items()
                if (manifest.kind, manifest.name) != (workflow.kind, workflow.name)
            }
        )
        givers = others.list_typed_values(workflow, {}, workflow.instructions_by_name)
        return [output.find_declaration(givers) or output for output in workflow.outputs]

    def can_give_empty_items(self, step: spec.WorkflowStep, name: str) -> bool:
        called = self.workflows.get(step.uses)
        if not (step.for_each and called):
            return False
        is_optional = any(output.name == name and output.optional for output in called.outputs)
        # A called workflow that gave no value leaves a null at its place in the list. The
        # step joins the lists of a ``many`` output, so those leave none.
        return is_optional and not any(
            output.name == name and output.many for output in self.list_typed_outputs(called)
        )

    def get_output_declaration(
        self,
        manifest: spec.App | spec.Workflow | spec.Step,
        instruction: spec.Instruction | spec.Step,
        output: spec.Output,
    ) -> spec.Entry:
        """``IndexError`` when no part gives the type."""
        if output.is_typed:
            return output
        records = manifest.records_by_name
        instructions = manifest.instructions_by_name
        for workflow in manifest.list_workflows().values():
            if not workflow.uses_instruction(instruction.name):
                continue
            givers = self.list_typed_values(workflow, records, instructions)
            if declaration := output.find_declaration(givers):
                # The first counts: a contract has one type for each output, and the check
                # refuses parts that differ.
                return declaration
        raise IndexError(f"No part gives the type of the output '{output.name}'.")

    def list_text_answers(
        self, workflow: spec.WorkflowPart, instructions: dict[str, spec.Instruction]
    ) -> list[str]:
        names = []
        for step in workflow.steps:
            # Not ``find_used``: the answers of a called Workflow file belong to its own run.
            givers = [step, instructions.get(step.instruction), self.steps.get(step.uses)]
            outputs = [output for giver in filter(None, givers) for output in giver.outputs]
            has_agent = self.has_agent(step)
            for output in outputs:
                output_type = output.get_type()
                # The markdown answer of an agent is the document of its call.
                is_text = output_type.is_prose and not (has_agent and output_type.is_document)
                if is_text and not output.many:
                    names.append(output.name)
        return names


@dataclass
class ManifestFile(registry.ChosenByKey):
    """``manifest`` is None when Druks cannot read the file. No refusal in ``refusals``
    names the file itself.

    An instance of this class itself is a file that is no text, or of a type that the format
    does not have, so no page changes it.

    ``path`` is None for a file that is not in the release: a new one, or one that the release
    no longer has. The path of a file of a release has no folder. ``origin`` is the one of
    ``SourceFile``."""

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
    kind: str | None = None
    name: str | None = None
    manifest: spec.Manifest | None = None
    refusals: list[Refusal] = field(default_factory=list)
    changed_at: datetime | None = None
    origin: str = FOLDER

    @classmethod
    def list_paths(cls, folder: Path) -> list[Path]:
        return sorted(folder.glob(f"*{cls.suffix}"))

    @classmethod
    def load(cls, path: Path) -> "ManifestFile":
        """The path and the text choose the class of the file, not ``cls``. A file that Druks
        cannot read comes back with a refusal."""
        changed_at = None
        try:
            changed_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            return cls.from_text(path.read_bytes().decode(), path=path, changed_at=changed_at)
        except OSError as error:
            refusal = Refusal(error.strerror)
        except UnicodeDecodeError:
            refusal = Refusal("The file is not UTF-8 text. Save it as UTF-8.")
        return cls.get_form(path)(path=path, refusals=[refusal], changed_at=changed_at)

    @classmethod
    def of_source(cls, source: SourceFile) -> "ManifestFile":
        folder = "" if source.origin == FOLDER else source.origin
        path = Path(folder, source.file_name)
        file = cls.from_text(source.text, path=path, changed_at=source.changed_at)
        file.origin = source.origin
        return file

    @classmethod
    def list_sources(cls, files: "Sequence[ManifestFile]") -> list[SourceFile]:
        """``files`` as a release holds them, also a wrong one. A release holds one file of each
        kind and name, so the second file of a name goes by its file name, which is the name of
        no agent."""
        sources = {}
        for file in files:
            source = file.source
            if (source.kind, source.name) in sources:
                source = replace(source, name=source.file_name)
            sources[source.kind, source.name] = source
        return [*sources.values()]

    @classmethod
    def from_text(
        cls, text: str, *, path: Path | None = None, changed_at: datetime | None = None
    ) -> "ManifestFile":
        """The text chooses the class of the result. With no ``path``, ``cls`` reads the
        text."""
        form = cls.get_form(path) if path else cls
        manifest = None
        refusals = []
        try:
            manifest = form.parse(text)
            kind, name = manifest.kind, manifest.name
        except ManifestError as error:
            refusals = error.refusals
            kind, name = form.read_identity(text)
        return form.get_class(kind)(
            path=path,
            text=text,
            kind=kind,
            name=name,
            manifest=manifest,
            refusals=refusals,
            changed_at=changed_at,
        )

    @staticmethod
    def get_form(path: Path) -> type["ManifestFile"]:
        return AgentFile if path.suffix == AgentFile.suffix else ManifestFile

    @classmethod
    def get_class(cls, kind: str | None) -> type["ManifestFile"]:
        if not kind:
            return UntypedFile
        return cls.by_key.get(kind, ManifestFile)

    @classmethod
    def parse(cls, text: str) -> spec.Manifest:
        """Raise ``ManifestError`` with each refusal that the text has by itself."""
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
            raise ManifestError(refusals=[Refusal(error.problem, line=line)]) from error
        # YAML raises a plain ValueError for a date that does not exist, such as 2026-13-01.
        except (yaml.YAMLError, ValueError) as error:
            reason = " ".join(str(error).split())
            raise ManifestError(reason.replace(' in "<unicode string>",', " at")) from error

    @classmethod
    def validate(cls, text: str) -> spec.Manifest:
        """The errors of YAML and of pydantic go to ``parse``, which makes them refusals."""
        return spec.MANIFEST.validate_python(yaml.load(text, Loader=UniqueKeyLoader))

    @classmethod
    def list_shape_refusals(cls, error: pydantic.ValidationError) -> list[Refusal]:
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
        reason = problem["msg"]
        key = ".".join(map(str, places))
        if problem["type"] == "extra_forbidden":
            reason = (
                f"The format has no key '{problem['loc'][-1]}' here. Remove the key, or "
                "correct its name."
            )
        elif places[-1:] == ("[key]",):
            # pydantic ends the places of a wrong key with a mark that is no key of the file,
            # so the refusal names the place in its words and gives the editor none.
            return [Refusal(f"{key}: {reason}")]
        return [Refusal(reason, key=key)]

    @staticmethod
    def compose(text: str) -> yaml.Node | None:
        """None when YAML cannot read ``text``."""
        try:
            return yaml.compose(text, Loader=UniqueKeyLoader)
        # YAML goes one call deeper for each value inside another, so a text with too many
        # levels raises RecursionError.
        except (RecursionError, yaml.YAMLError):
            return None

    @classmethod
    def read_identity(cls, text: str) -> tuple[str | None, str | None]:
        """The ``kind`` and the ``name``, with no check of the text. Each is None when the text
        does not give it."""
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
        """None for a watcher that comes with a service, which no page changes."""
        return self.path.name if self.path and self.origin == FOLDER else None

    @property
    def source(self) -> SourceFile:
        """This file as a release holds it. One whose text gives no name goes by the name of
        the file."""
        return SourceFile(
            # ``kind: Agent`` in a YAML file declares no agent.
            kind="" if self.kind in (None, "Agent") else self.kind,
            name=self.name or self.path.stem,
            file_name=self.path.name,
            text=self.text,
            changed_at=self.changed_at,
        )

    @property
    def title(self) -> str:
        return spec.make_label(self.name or self.path.stem)

    @property
    def problems(self) -> list[str]:
        return [refusal.page_text for refusal in self.refusals]

    @property
    def joint_refusals(self) -> list[Refusal]:
        """``refusals`` for a list with those of other files, so each one names its file."""
        return [replace(refusal, path=self.path) for refusal in self.refusals]

    def drop_own_path(self, joint: list[Refusal]) -> list[Refusal]:
        return [
            replace(refusal, path=None) if refusal.path == self.path else refusal
            for refusal in joint
        ]

    def add_refusal(self, reason: str) -> None:
        self.refusals.append(Refusal(reason))

    def add_refusals(self, joint: list[Refusal]) -> None:
        """Only those of ``joint`` that are of this file."""
        self.refusals += [refusal for refusal in self.drop_own_path(joint) if not refusal.path]

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        return self.manifest

    @property
    def run_kinds(self) -> list[str]:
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

    def get_map_fields(self, manifests: ManifestSet) -> dict:
        """What the Map shows only of a file of this class. ``manifests`` holds each file that
        Druks can read."""
        return {}

    def with_loaded(self, catalog: Catalog) -> "ManifestFile":
        """A copy of this file with ``loaded``, its manifest in ``catalog``, what Druks runs.
        This file itself when ``catalog`` has none of its type and name."""
        # A broken file can hide its name. Druks gives a new file the name of its workflow,
        # so the name of the file then tells which one it is.
        loaded = catalog.get_file(self.name or self.path.stem)
        if not loaded:
            return self
        file_class = self.get_class(loaded.kind)
        # ast-grep-ignore: rule-2 -- An empty ``kind`` is a wrong type, and not a hidden one.
        if self.kind is not None and type(self) is not file_class:
            return self
        fields = {"kind": loaded.kind, "name": loaded.name, "loaded": loaded}
        return file_class(**vars(self) | fields)

    def names_workflow(self, name: str) -> bool:
        if self.manifest:
            return name in self.manifest.list_named_files()
        # In a file that Druks cannot read, the name anywhere is enough, because it can be
        # in a key with a problem.
        return bool(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", self.text))

    def list_step_files(self, step_names: set[str]) -> list[str]:
        return []

    def check_replacement(self, new: "ManifestFile") -> None:
        """Raise ``ManifestError`` when a page cannot put ``new`` in the place of this file."""
        # A new file can be a Watcher file, such as the copy of the watcher of a service,
        # but no page edits one.
        allowed = [
            kind
            for kind, file_class in self.by_key.items()
            if (file_class.can_edit if self.path else file_class.can_create)
        ]
        if new.kind not in allowed:
            raise ManifestError(
                f"Write a {' or '.join(allowed)} file. Install other files with "
                "`druks apps install`.",
                key="kind",
            )
        # The runs of a workflow are under its name, so a save keeps the kind and the name.
        if self.kind and new.kind != self.kind:
            raise ManifestError(
                f"The file {self.file_name} has the kind '{self.kind}'. Keep this kind.",
                key="kind",
            )
        if self.name and new.name != self.name:
            raise ManifestError(
                f"The file {self.file_name} holds the {new.kind.lower()} '{self.name}'. "
                f"Write 'name: {self.name}'.",
                key="name",
            )

    def check_creation(self, file_names: Container[str]) -> None:
        """Raise ``ManifestError`` when a page cannot add this new file to a release with
        ``file_names``, although its text passes the check."""
        if self.file_name in file_names:
            kind = self.kind.lower()
            raise ManifestError(
                f"There is a file {self.file_name} already, and Druks gives the file of the "
                f"{kind} '{self.name}' that name. Give the {kind} another name.",
                key="name",
            )

    def duplicate(self) -> Self:
        """Raise ``ManifestError``: only a Workflow file with a name has a copy."""
        raise ManifestError("Select a Workflow file with a name.")

    def locate(self, refusals: list[Refusal]) -> list[dict]:
        """``refusals`` for the editor of this text. A refusal of another file has no key and
        no line."""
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
        """When the text does not have all of ``key``, the line of the last part that it has.
        None when it has no part."""
        if not (root and key):
            return
        line = None
        node = root
        for part in key.split("."):
            found = []
            if node.id == "mapping":
                found = [(name, value) for name, value in node.value if name.value == part]
            elif node.id == "sequence":
                found = [
                    (item, item) for index, item in enumerate(node.value) if str(index) == part
                ]
            if not found:
                break
            marker, node = found[0]
            line = marker.start_mark.line + 1
        return line


@dataclass
class UntypedFile(ManifestFile):
    """A file whose text gives no type, or a new file that has no text yet."""

    # So that an admin can repair the release.
    can_edit: ClassVar[bool] = True
    can_remove: ClassVar[bool] = True


@dataclass
class AgentFile(ManifestFile):
    """The class has no ``key``, because ``kind: Agent`` in a YAML file declares no
    agent."""

    suffix: ClassVar[str] = ".md"
    # An agent can have the name of a workflow.
    shares_names: ClassVar[bool] = False

    def __post_init__(self) -> None:
        # Druks takes a Markdown file for an Agent file also when its text gives no type.
        self.kind = "Agent"

    @classmethod
    def get_class(cls, kind: str | None) -> type[ManifestFile]:
        return AgentFile

    @staticmethod
    def split(text: str) -> tuple[str, str, str]:
        """The keys of ``text``, the line that ends them, and the text below it. The last two
        are empty when no line ends the keys."""
        return text.replace("\r\n", "\n").partition("\n---\n")

    @classmethod
    def validate(cls, text: str) -> spec.Agent:
        # The second line of hyphens can be the last line of the text.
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
        # Druks reads an Agent file as one kind, so the places of a problem do not start with
        # the kind.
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
        refusals = []
        for slug, paths in paths_by_slug.items():
            if len(paths) > 1:
                reason = (
                    f"More than one file names the agent '{slug}': {', '.join(map(str, paths))}. "
                    "Keep only one file."
                )
                refusals += [Refusal(reason, path=path) for path in paths]
        return refusals

    @property
    def source(self) -> SourceFile:
        return replace(super().source, kind="Agent")

    @property
    def declares_agent(self) -> bool:
        if self.manifest:
            return True
        # A folder can hold Markdown files that declare no agent. A byte order mark hides the
        # first line from the check, which says so.
        text = (self.text or "").removeprefix("\ufeff")
        return text.startswith(("---\n", "---\r\n")) and self.read_identity(text)[0] == "Agent"


@dataclass
class AppFile(ManifestFile, key="App"):
    """Only an operator changes it, with ``druks apps install``."""

    @property
    def typed_entries(self) -> list[spec.Entry]:
        return [field for record in self.manifest.records for field in record.fields]

    def get_map_fields(self, manifests: ManifestSet) -> dict:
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
    """``loaded`` is the manifest of this type and name that Druks runs, and ``state`` says how
    the file differs from it. ``release_files.ReleaseFiles`` sets the two, so a file from
    ``load`` or ``of_source`` has neither."""

    loaded: spec.Manifest | None = None
    state: FileState | None = None

    @property
    def shown_manifest(self) -> spec.Manifest | None:
        return self.loaded or self.manifest

    def compare(self, manifests: ManifestSet, catalog: Catalog) -> None:
        """Set ``state``. ``manifests`` holds each file that Druks can read, one for each
        name."""
        if self.loaded and self.manifest:
            names = {manifest.name for manifest in manifests.values()}
            if self.manifest.list_named_files() - names:
                # Nothing says what changed in a file that Druks cannot read, so the comparison
                # leaves out the files that this one names.
                is_same = self.manifest.get_fingerprint({}) == self.loaded.get_fingerprint({})
            else:
                digest = catalog.workflows[self.name].digest
                is_same = self.manifest.get_fingerprint(manifests.steps) == digest
            self.state = FileState.LOADED if is_same else FileState.CHANGED
        elif self.loaded:
            self.state = FileState.CHANGED
        else:
            self.state = FileState.NEW


@dataclass
class WorkflowFile(RunnableFile, key="Workflow"):
    can_create: ClassVar[bool] = True
    can_edit: ClassVar[bool] = True
    can_remove: ClassVar[bool] = True
    can_be_used: ClassVar[bool] = True

    def list_step_files(self, step_names: set[str]) -> list[str]:
        # The file names Workflow files too.
        return sorted(step_names & self.shown_manifest.list_named_files())

    def duplicate(self) -> Self:
        if not self.name:
            return super().duplicate()
        root = self.compose(self.text)
        if not root:
            raise ManifestError("Fix the YAML before you duplicate the workflow.")
        key, value = next(entry for entry in root.value if entry[0].value == "name")
        start = value.start_mark.index
        # An alias has the marks of its anchor, which is before the key.
        if start < key.end_mark.index:
            raise ManifestError("Write the value of 'name' here. Remove its alias.")
        name = f"{self.name}-copy"
        # A splice and not a dump of the YAML, so the comments and the order of the file stay.
        text = self.text[:start] + name + self.text[value.end_mark.index :]
        return WorkflowFile(text=text, kind=self.kind, name=name, changed_at=self.changed_at)

    def get_map_fields(self, manifests: ManifestSet) -> dict:
        return {
            "inputs": self.manifest.inputs,
            "outputs": manifests.list_typed_outputs(self.manifest),
        }


@dataclass
class StepFile(ManifestFile, key="Step"):
    can_create: ClassVar[bool] = True
    can_edit: ClassVar[bool] = True
    can_be_used: ClassVar[bool] = True

    @property
    def typed_entries(self) -> list[spec.Entry]:
        return self.manifest.inputs

    @property
    def service_names(self) -> list[str]:
        return [*self.manifest.access, *self.manifest.secrets]

    def get_map_fields(self, manifests: ManifestSet) -> dict:
        return {"inputs": self.manifest.inputs, "outputs": self.manifest.outputs}


@dataclass
class ServiceFile(ManifestFile, key="Service"):
    """Only an operator changes it, with ``druks apps install``."""


@dataclass
class WatcherFile(RunnableFile, key="Watcher"):
    """A service can come with one."""

    can_create: ClassVar[bool] = True

    @property
    def run_kinds(self) -> list[str]:
        return [self.manifest.name]

    @property
    def service_names(self) -> list[str]:
        return [self.manifest.watches, *self.manifest.access]

    def get_map_fields(self, manifests: ManifestSet) -> dict:
        return {
            "event": self.manifest.emits.name,
            "schedule": self.manifest.runs.on_schedule,
            "timezone": get_settings().timezone,
        }

    def is_replaced_in(self, manifests: ManifestSet) -> bool:
        names = {manifest.name for manifest in manifests.values()}
        return self.name in names or self.manifest.emits.name in manifests.watchers_by_event

    def check_creation(self, file_names: Container[str]) -> None:
        # The code of ``run`` runs inside Druks, where it can reach the database and the
        # vault, so only an operator installs it.
        if self.manifest.run:
            raise ManifestError(
                "Druks cannot save a watcher with 'run' here. Write the watcher with 'call', or "
                "install it on the server.",
                key="run",
            )
        super().check_creation(file_names)
