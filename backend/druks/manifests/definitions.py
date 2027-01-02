"""What the files of a release declare, as the classes that run them."""

import asyncio
import logging
from collections import abc, defaultdict
from functools import cached_property, lru_cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Self, TypeVar

from blinker import signal
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.catalog.enums import ReleaseState
from druks.catalog.files import FileSet
from druks.catalog.models import Release
from druks.catalog.reader import VERSION
from druks.durable.exceptions import DefinitionError

from . import check, loader, spec
from .exceptions import ManifestError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from druks.apps import App
    from druks.services import Service
    from druks.workflows import Instruction, Workflow

logger = logging.getLogger(__name__)

Made = TypeVar("Made")

# How many releases, and how many classes of them, a process keeps. A run keeps its own class.
KEPT_RELEASES = 16
KEPT_CLASSES = 1024

# It takes longer to read the text of a file than to make its class.
parse = lru_cache(KEPT_CLASSES)(check.parse_file)


class Definitions(registry.Definitions):
    """The manifest files of one release by their names, and the classes that Druks makes of
    them. Nothing registers, so a process holds the classes of many releases. Two releases
    share the class of a file while the file, and each file that it names, stay the same."""

    def __init__(self, files: FileSet, manifests: abc.Iterable[spec.Manifest]) -> None:
        super().__init__(files.release_id)
        self.files = files
        self.failures = {}
        self._digests = {}
        named = defaultdict(dict)
        for manifest in manifests:
            named[manifest.kind][manifest.name] = manifest
        self.app_files: dict[str, spec.App] = named["App"]
        self.workflow_files: dict[str, spec.Workflow] = named["Workflow"]
        self.step_files: dict[str, spec.Step] = named["Step"]
        self.watcher_files: dict[str, spec.Watcher] = named["Watcher"]
        self.service_files: dict[str, spec.Service] = named["Service"]

    @classmethod
    def read(cls, files: FileSet) -> Self:
        """The definitions of ``files``. A file that this build of Druks cannot read stops no
        other file: only what needs it fails."""
        manifests, failures = {}, {}
        for file in files.files:
            # An agent is a row of its own, which a change of its file updates.
            if file.kind != "Agent":
                path = Path(file.file_name)
                try:
                    manifests[path] = parse(path, file.text)
                except ManifestError as error:
                    failures[file.name] = error
        check.register_named_services(manifests)
        definitions = cls(files, manifests.values())
        definitions.failures |= failures
        return definitions

    @classmethod
    async def of(cls, session: AsyncSession, release_id: str) -> Self:
        """The definitions of the release ``release_id``. Raise ``DefinitionError`` when Druks
        does not keep its files any more."""
        current = registry.get_definitions()
        if current.release_id == release_id:
            return current
        if kept := _releases.pop(release_id, None):
            # The one that was read last is the last one to go.
            _releases[release_id] = kept
            return kept
        release = await session.get(Release, release_id)
        # A release from before releases held files has no digest.
        if not release or release.state != ReleaseState.LIVE or not release.files_digest:
            raise DefinitionError(
                "Druks does not keep the version of the file that this run started on any more. "
                "Start it again, or continue on the current file."
            )
        files = await FileSet.of(session, release_id)
        definitions = _releases[release_id] = await asyncio.to_thread(cls.read, files)
        if len(_releases) > KEPT_RELEASES:
            del _releases[next(iter(_releases))]
        return definitions

    def get_workflow(self, kind: str) -> "type[Workflow]":
        """The class for a run of ``kind`` that started on this release, also when nothing
        starts a run of it now. Raise ``DefinitionError`` when this build of Druks cannot make
        it."""
        app_name = kind.rpartition(".")[0]
        name = app_name or kind
        try:
            if app_name in self.app_files:
                return self._get_app_workflow(app_name, kind)
            if manifest := self.workflow_files.get(kind) or self.watcher_files.get(kind):
                return self._make_workflow(manifest)
            reason = self.failures.get(name, "the release does not hold it")
        except Exception as error:
            logger.exception("Druks cannot make %s of the release %s", kind, self.release_id)
            reason = error
        file_names = [file.file_name for file in self.files.files if file.name == name]
        reason = " ".join(str(reason).splitlines()).removesuffix(".")
        raise DefinitionError(
            f"Druks {VERSION} cannot run the version of {file_names[0] if file_names else name} "
            f"that this run started on: {reason}. Start it again, or continue on the current "
            "file."
        )

    def get_app_workflows(self, app: "type[App]") -> "abc.Mapping[str, type[Workflow]]":
        manifest = self.app_files.get(app.name)
        if not manifest:
            return {}
        make = partial(
            loader.declare_workflows, app, manifest, self.step_files, self.workflow_files
        )
        return self._make((self.get_digest(manifest), app), make)

    def takes(self, event: str) -> bool:
        """Whether a workflow or a record of these files takes the event ``event``."""
        return event in self._taken_events

    @cached_property
    def _taken_events(self) -> set[str]:
        # An app that druks.toml turns off takes nothing.
        apps = [app for name, app in self.app_files.items() if name in registry.app_registry]
        workflows = [*self.workflow_files.values()]
        for app in apps:
            workflows += app.workflows
        holders = [workflow.runs for workflow in workflows]
        holders += [record.saves for app in apps for record in app.records if record.saves]
        return {event for holder in holders for event in holder.on_event}

    @cached_property
    def workflows(self) -> "abc.Mapping[str, type[Workflow]]":
        running = [*self.workflow_files.values()]
        for watcher in self.watcher_files.values():
            event = watcher.emits.name
            # A Python subscriber takes an event too.
            if self.takes(event) or any(signal(event).receivers_for(event)):
                running.append(watcher)
            else:
                logger.info(
                    "Nothing takes the event %s of the watcher %s, so Druks does not run it.",
                    event,
                    watcher.name,
                )
        made = {}
        for file in running:
            # One file that this process cannot make stops no other one.
            try:
                made[file.name] = self._make_workflow(file)
            except Exception as error:
                logger.exception(
                    "Druks cannot make %s of the release %s", file.name, self.release_id
                )
                self.failures[file.name] = error
        return made

    @cached_property
    def instructions(self) -> "abc.Mapping[str, Instruction]":
        declared = [
            instruction
            for workflow in self.workflows.values()
            if workflow.manifest
            for instruction in workflow.instructions.values()
        ] + [
            self._make(self.get_digest(file), partial(loader.declare_step_file, file))
            for file in self.step_files.values()
            if file.prompt
        ]
        return {instruction.id: instruction for instruction in declared}

    @cached_property
    def events(self) -> "abc.Mapping[str, type[BaseModel]]":
        return {
            watcher.emits.name: loader.declare_event(watcher)
            for watcher in self.watcher_files.values()
        }

    @cached_property
    def services(self) -> "abc.Mapping[str, type[Service]]":
        return {
            name: make_once(self.get_digest(file), partial(loader.declare_service, file))
            for name, file in self.service_files.items()
        }

    def get_digest(self, manifest: spec.Manifest) -> str:
        """The same for two releases in which ``manifest`` declares the same, with each file
        that decides its class: each Step file and each Workflow file that it uses, those that
        they use, the watcher of each event that it takes, and the service that it polls."""
        key = (manifest.kind, manifest.name)
        if key not in self._digests:
            parts = {}
            waiting = [manifest]
            while waiting:
                part = waiting.pop()
                if (part.kind, part.name) not in parts:
                    parts[part.kind, part.name] = part
                    waiting += self._list_used(part)
            self._digests[key] = spec.get_fingerprint([parts[name] for name in sorted(parts)])
        return self._digests[key]

    def _list_used(self, manifest: spec.Manifest) -> list[spec.Manifest]:
        if manifest.kind == "Watcher":
            return [file for name, file in self.service_files.items() if name == manifest.watches]
        if manifest.kind not in ("App", "Workflow"):
            return []
        workflows = manifest.workflows if manifest.kind == "App" else [manifest]
        holders = [workflow.runs for workflow in workflows]
        if manifest.kind == "App":
            holders += [record.saves for record in manifest.records if record.saves]
        names = {step.uses for workflow in workflows for step in workflow.steps}
        files = [*self.step_files.values(), *self.workflow_files.values()]
        return [file for file in files if file.name in names] + [
            watcher
            for watcher in self.watcher_files.values()
            if any(watcher.emits.name in holder.on_event for holder in holders)
        ]

    def _make(self, key: abc.Hashable, make: abc.Callable[[], Made]) -> Made:
        # The loader looks up the services that the files name.
        with registry.pin(self):
            return make_once(key, make)

    def _make_workflow(self, file: spec.Workflow | spec.Watcher) -> "type[Workflow]":
        if file.kind == "Watcher":
            make = partial(loader.declare_watcher, file)
        else:
            watchers = [*self.watcher_files.values()]
            make = partial(
                loader.declare_workflow_file, file, self.step_files, self.workflow_files, watchers
            )
        return self._make(self.get_digest(file), make)

    def _get_app_workflow(self, name: str, kind: str) -> "type[Workflow]":
        """The workflow ``kind`` of the App file ``name`` of this release. It works on the
        tables of the file that this process loaded at its start."""
        app = registry.app_registry.get(name)
        if not app or not app.has_app_file:
            raise ManifestError("the app is not installed any more")
        manifest = self.app_files[name]
        if get_tables(manifest) == get_tables(app.manifest):
            return self.get_app_workflows(app)[kind]
        # The tables changed. A workflow that is the same in both files works on both.
        workflow = next(each for each in manifest.workflows if f"{name}.{each.name}" == kind)
        current = registry.get_workflow(kind)
        if current and current._fingerprint == workflow.get_fingerprint(self.step_files):
            return current
        raise ManifestError("the records of the app changed")


def get_tables(manifest: spec.App) -> tuple:
    """What decides the tables of an App file, as ``loader.declare_records`` makes them."""
    return (
        manifest.python,
        manifest.records,
        manifest.records_with_pages,
        manifest.records_counted_by_days,
        {workflow.record for workflow in manifest.workflows if workflow.runs.skip_unchanged},
    )


def make_once(key: abc.Hashable, make: abc.Callable[[], Made]) -> Made:
    """What ``make`` makes of the files that ``key`` stands for, made only once while the
    process keeps it."""
    made = _classes.pop(key, None) or make()
    _classes[key] = made
    if len(_classes) > KEPT_CLASSES:
        del _classes[next(iter(_classes))]
    return made


_releases: dict[str, Definitions] = {}
_classes: dict[abc.Hashable, object] = {}
