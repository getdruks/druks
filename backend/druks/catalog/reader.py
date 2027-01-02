from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from os import environ
from typing import TYPE_CHECKING, Self

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.settings import get_settings

from .enums import ReleaseState
from .exceptions import CatalogMissingError, NoReleaseError
from .files import FileSet
from .models import CatalogRecord, Installation, Release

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
        """The catalog of the release that the worker runs: the one that it loaded at its last
        start. Until a worker has started, it is the release that this process loaded. A release
        that someone installed since runs after the next start. A transaction asks the database
        once which one that is, so every read in it is of one release."""
        transaction, catalog = session.info.get("catalog", (None, None))
        if transaction and transaction is session.sync_session.get_transaction():
            return catalog
        # A read of the catalog writes nothing of its caller. A flush would also expire the
        # facts of a changed run, which its caller reads next.
        is_described = (
            select(CatalogRecord)
            .where(CatalogRecord.release_id == Release.id, CatalogRecord.stamp == get_stamp())
            .exists()
        )
        with session.no_autoflush:
            release_id = await session.scalar(
                select(Release.id)
                .where(Release.state == ReleaseState.LIVE)
                .order_by(
                    # After an upgrade, web can start before the worker. Then this build did not
                    # describe the release that the worker of the older build ran.
                    is_described.desc(),
                    Release.activated_at.desc().nulls_last(),
                    Release.files_digest.is_not_distinct_from(FileSet.loaded.digest).desc(),
                    Release.id.in_(select(Installation.current_release)).desc(),
                    Release.id.desc(),
                )
                .limit(1)
            )
        if not release_id:
            raise NoReleaseError
        catalog = await cls.of(session, release_id)
        # A session that commits each statement has no transaction here, and asks each time.
        session.info["catalog"] = session.sync_session.get_transaction(), catalog
        return catalog

    @classmethod
    async def of(cls, session: AsyncSession, release_id: str) -> Self:
        """The catalog of ``release_id``, as this build of Druks described it."""
        from .records import RECORDS  # noqa: PLC0415

        stamp = get_stamp()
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
        release that it started on, and a run of a Python class has the one of the worker.
        So has a run whose release this build of Druks did not describe."""
        current = await cls.current(session)
        if run.release_id in (None, current.release_id):
            return current
        workflow = current.workflows.get(run.kind)
        if workflow and not workflow.is_manifest:
            return current
        try:
            catalog = await cls.of(session, run.release_id)
        except CatalogMissingError:
            return current
        return catalog if run.kind in catalog.workflows else current

    @classmethod
    async def for_run(cls, session: AsyncSession, run: "Run") -> "records.WorkflowRecord | None":
        """The workflow of ``run``, as the files of its release declare it. None when no
        release has a workflow of its kind."""
        return (await cls.of_run(session, run)).workflows.get(run.kind)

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
        worker loaded it, so that a field that an admin hid since stays off the page."""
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
