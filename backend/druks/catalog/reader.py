from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from os import environ
from typing import TYPE_CHECKING, Self

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.registry import get_definitions
from druks.settings import get_settings

from .exceptions import CatalogMissingError, NoReleaseError
from .models import CatalogRecord, Installation

if TYPE_CHECKING:
    from druks.durable.models import Run
    from druks.manifests import spec

    from . import records

VERSION = version("druks")
# How many catalogs a process keeps. Most reads are of the current one.
KEPT_CATALOGS = 16


def get_build() -> str:
    """The build of Druks that this process runs: that of the image, or the version of the
    package."""
    return environ.get("DRUKS_BUILD") or VERSION


def get_stamp() -> str:
    """What the records of a release come from beside the release itself: the build of Druks,
    and the apps and the services that druks.toml turns off. Nothing else of the two tables
    is in the stamp, because no record holds it and a value there can be a secret."""
    settings = get_settings()
    turned_off = [
        sorted(name for name, entry in table.items() if not entry.get("enabled", True))
        for table in (settings.apps, settings.services)
    ]
    return sha256(repr((get_build(), turned_off)).encode()).hexdigest()


@dataclass(frozen=True)
class Catalog:
    """What a release declares, as records: each kind by the key of the record, in the order
    of the keys. Nothing changes a catalog. Another release has another one."""

    release_id: str
    # The apps that the installation has on.
    apps: "Mapping[str, records.AppRecord]"
    workflows: "Mapping[str, records.WorkflowRecord]"
    subjects: "Mapping[str, records.SubjectRecord]"
    pages: "Mapping[str, records.PageRecord]"
    operations: "Mapping[str, records.OperationRecord]"
    tools: "Mapping[str, records.ToolRecord]"
    instructions: "Mapping[str, records.InstructionRecord]"
    bots: "Mapping[str, records.BotRecord]"
    # Each service that Druks knows, also one that druks.toml turns off.
    services: "Mapping[str, records.ServiceRecord]"
    events: "Mapping[str, records.EventRecord]"
    subscriptions: "Mapping[str, records.SubscriptionRecord]"
    watchers: "Mapping[str, records.WatcherRecord]"
    tasks: "Mapping[str, records.TaskRecord]"
    browser_sessions: "Mapping[str, records.BrowserSessionRecord]"

    @classmethod
    async def current(cls, session: AsyncSession) -> Self:
        """The catalog of the release that this process runs, or of the one that the request
        or the tick of the caller keeps. ``Pointer`` moves the process to each new release. A
        command that loads no apps reads the current release of the installation."""
        release_id = get_definitions().release_id
        if not release_id:
            # A read of the catalog writes nothing of its caller. A flush would also expire the
            # facts of a changed run, which its caller reads next.
            with session.no_autoflush:
                release_id = await session.scalar(select(Installation.current_release))
        if not release_id:
            raise NoReleaseError
        return await cls.of(session, release_id)

    @classmethod
    async def of(cls, session: AsyncSession, release_id: str, stamp: str | None = None) -> Self:
        """The catalog of ``release_id``, as this build of Druks described it, or as the build
        and the druks.toml of ``stamp`` did."""
        from .records import RECORDS  # noqa: PLC0415

        stamp = stamp or get_stamp()
        if catalog := _catalogs.pop((release_id, stamp), None):
            # The one that was read last is the last one to go.
            _catalogs[release_id, stamp] = catalog
            return catalog
        with session.no_autoflush:
            rows = await session.execute(
                select(CatalogRecord.kind, CatalogRecord.record).where(
                    CatalogRecord.release_id == release_id, CatalogRecord.stamp == stamp
                )
            )
        found = [(kind, RECORDS[kind].model_validate(record)) for kind, record in rows]
        if not found:
            raise CatalogMissingError(release_id)
        kinds = {f"{kind}s": {} for kind in RECORDS}
        for kind, record in sorted(found, key=lambda each: each[1].key):
            kinds[f"{kind}s"][record.key] = record
        # The records of one release and one stamp never change.
        catalog = _catalogs[release_id, stamp] = cls(release_id, **kinds)
        if len(_catalogs) > KEPT_CATALOGS:
            del _catalogs[next(iter(_catalogs))]
        return catalog

    @classmethod
    async def of_run(cls, session: AsyncSession, run: "Run") -> Self:
        """The catalog that holds the workflow of ``run``. A run of a manifest file keeps the
        release that it started on, and a run of a Python class has the current one. An
        upgrade describes only the current release again, so an earlier one can have only the
        description of an earlier build.

        When Druks has none of the release any more, this is the current catalog. Then its
        ``release_id`` is not that of ``run``, and its file can be another version than the one
        of ``run``."""
        current = await cls.current(session)
        if run.release_id in (None, current.release_id):
            return current
        workflow = current.workflows.get(run.kind)
        if workflow and not workflow.is_manifest:
            return current
        try:
            catalog = await cls.of(session, run.release_id)
        except CatalogMissingError:
            stamp = await CatalogRecord.get_stamp_with(session, run.release_id, run.kind)
            if not stamp:
                return current
            try:
                catalog = await cls.of(session, run.release_id, stamp)
            except (KeyError, ValidationError):
                # This build has other records than the one that wrote these.
                return current
        return catalog if run.kind in catalog.workflows else current

    @classmethod
    async def for_run(cls, session: AsyncSession, run: "Run") -> "records.WorkflowRecord | None":
        """The workflow of ``run``, as the files of its release declare it. None when no
        release has a workflow of its kind."""
        return (await cls.of_run(session, run)).workflows.get(run.kind)

    def has_same_app_files(self, other: Self) -> bool:
        """Whether ``other`` has the same App files, and they ask the same of each service."""
        return self._app_files == other._app_files

    @property
    def _app_files(self) -> list[tuple]:
        return [(app.manifest, app.services) for app in self.apps.values() if app.has_app_file]

    @property
    def python_kinds(self) -> list[str]:
        """The kinds of the workflows that are Python classes. Each other kind of a run is of
        a manifest file, also one that the release does not have any more."""
        return [kind for kind, workflow in self.workflows.items() if not workflow.is_manifest]

    def subject_of(self, workflow: "records.WorkflowRecord") -> "records.SubjectRecord | None":
        """What the runs of ``workflow`` are about."""
        if workflow.subject_type:
            return self.subjects[f"{workflow.subject_app}.{workflow.subject_type}"]

    def subjects_of(self, app: str) -> "list[records.SubjectRecord]":
        """What the workflows of ``app`` are about, by subject type. The app that defines a
        subject can be another one."""
        keys = {
            f"{workflow.subject_app}.{workflow.subject_type}"
            for workflow in self.workflows.values()
            if workflow.app == app and workflow.subject_type
        }
        return sorted(
            (self.subjects[key] for key in keys), key=lambda subject: subject.subject_type
        )

    def pages_of(self, app: str) -> "list[records.PageRecord]":
        """The pages of ``app``, in the order that a request matches them."""
        pages = [page for page in self.pages.values() if page.app == app]
        return sorted(pages, key=lambda page: page.match_key)

    def instructions_of(self, app: str) -> "list[records.InstructionRecord]":
        """The instructions of ``app``, without its Bot."""
        return [each for each in self.instructions.values() if each.app == app]

    def get_bot(self, app: str) -> "records.BotRecord | None":
        """The bot of ``app``, which has at most one."""
        return self.bots.get(f"{app}.bot")

    def records_of(self, workflow: "records.WorkflowRecord") -> "dict[str, spec.Record]":
        """The records of the App file that holds ``workflow``, by name. A Workflow file has
        none."""
        app = workflow.app and self.apps[workflow.app]
        if app and app.manifest:
            return {record.name: record for record in app.manifest.records}
        return {}

    @classmethod
    async def records_of_run(cls, session: AsyncSession, run: "Run") -> "dict[str, spec.Record]":
        """``records_of`` the workflow of ``run``. A record that the app still has is as the
        current release declares it, so that a field that an admin hid since stays off the
        page."""
        catalog, current = await cls.of_run(session, run), await cls.current(session)
        workflow = catalog.workflows[run.kind]
        newest = current.records_of(workflow) if workflow.app in current.apps else {}
        return catalog.records_of(workflow) | newest

    def get_file(self, name: str) -> "spec.Workflow | spec.Watcher | None":
        """The Workflow file or the Watcher file ``name`` that Druks runs."""
        workflow = self.workflows.get(name)
        if not workflow or workflow.app:
            return None
        return self.watchers[name].manifest if workflow.is_watcher else workflow.manifest

    def list_services(self) -> "list[records.ServiceRecord]":
        """The services that people and agents can set up. A service with no card field has
        nothing to set up."""
        return [
            service
            for service in self.services.values()
            if service.is_enabled and service.has_card_fields
        ]

    def get_service(self, slug: str) -> "records.ServiceRecord | None":
        """The service ``slug``, while druks.toml leaves it in the installation."""
        service = self.services.get(slug)
        return service if service and service.is_enabled else None


_catalogs: dict[tuple[str, str], Catalog] = {}
