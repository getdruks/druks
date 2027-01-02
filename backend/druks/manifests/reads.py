"""What one account reads of an App file, for the pages of the app. ``druks.inbox.rows`` asks
the same questions for the Inbox and the dock, which run without the classes of the app."""

from collections.abc import Sequence
from datetime import datetime
from functools import cached_property
from zoneinfo import ZoneInfo

from sqlalchemy import (
    CTE,
    Select,
    Subquery,
    Text,
    case,
    cast,
    literal,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement

from druks import models, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.catalog import Catalog
from druks.durable.enums import STOPPED_STATES
from druks.durable.models import Run
from druks.ui.page import PageRoute

from . import spec
from .models import RecordRow


class AppReads:
    """The App file ``app`` as ``account`` sees it: its rows with pages, the work that needs
    the account or stopped, and the links between its pages."""

    def __init__(self, session: AsyncSession, app: type[App], account: Account | None) -> None:
        self.session = session
        self.app = app
        self.account = account
        self.manifest: spec.App = app.manifest

    def get_model(self, record_name: str) -> type[RecordRow]:
        """The table class of the record ``record_name``."""
        return RecordRow.get_class(self.app, record_name)

    @cached_property
    def models_with_pages(self) -> list[type[RecordRow]]:
        """The table classes of the records whose rows have pages."""
        names = self.manifest.records_with_pages
        return [
            self.get_model(record.name) for record in self.manifest.records if record.name in names
        ]

    @property
    def subject_types(self) -> list[str]:
        return [model.subject_type for model in self.models_with_pages]

    def find_page(self, path: str) -> PageRoute | None:
        pages = {page.route: page for page in self.app.page_routes.all()}
        return pages.get(path)

    def get_list_link(self, record: spec.Record) -> ui.Link:
        """Open the page at the list path, also when the package declares it. The list stays
        open even when the caller sees only one row."""
        page = self.find_page(f"/{models.snake_name(record.name)}")
        return ui.Link(page.label, page=page.name)

    async def select_attention(self, subject_types: Sequence[str]) -> Subquery:
        """The rows of ``subject_types`` that need the caller or have stopped. A question for
        someone else still takes precedence over a failure on the same row."""
        catalog = await Catalog.current(self.session)
        status_runs = Run.get_status_runs(self.app.workflows.all(), self.account, catalog)
        return (
            select(status_runs)
            .where(
                status_runs.c.subject_app == self.app.name,
                status_runs.c.subject_type.in_(subject_types),
                status_runs.c.needs_answer | status_runs.c.state.in_(STOPPED_STATES),
            )
            .subquery()
        )

    async def select_listed_work(self, model: type[RecordRow]) -> Select:
        """The work of ``select_attention`` on the rows that the rows of ``model`` list, each
        with the id of the row that lists it. The work of one owner has the questions for the
        caller first, and then the order of its lists. Only the rows that a row lists itself
        count, not the rows that these list."""
        lists = []
        subject_types = []
        for position, name in enumerate(self.manifest.list_listed_subjects(model.record)):
            listed = model.get_model(name)
            visible = listed.get_visible_rows(self.account)
            subject_types.append(listed.subject_type)
            lists.append(
                select(
                    visible.c[model.record.link_column].label("owner_id"),
                    literal(position).label("position"),
                    literal(listed.subject_type).label("subject_type"),
                    visible.c.id,
                )
            )
        listed_rows = union_all(*lists).subquery()
        listed_id = cast(listed_rows.c.id, Text)
        work = await self.select_attention(subject_types)
        on_row = (work.c.subject_type == listed_rows.c.subject_type) & (
            work.c.subject_id == listed_id
        )
        return (
            select(
                listed_rows.c.owner_id,
                listed_rows.c.subject_type,
                listed_id,
                work.c.needs_answer,
                work.c.state,
            )
            .join_from(listed_rows, work, on_row)
            .order_by(
                listed_rows.c.owner_id,
                case((work.c.needs_answer, 0), else_=1),
                listed_rows.c.position,
                listed_rows.c.id,
            )
        )

    def has_row_page(self, work: CTE | Subquery) -> ColumnElement[bool]:
        """Whether ``work`` is on a row with a page. ``AppFileRows`` of the Inbox has the same
        rule, so that the dock and Overview count the same questions."""
        return (
            work.c.subject_id.is_not(None)
            & (work.c.subject_app == self.app.name)
            & work.c.subject_type.in_(self.subject_types)
        )

    async def get_rows_by_identity(
        self, identities: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], RecordRow]:
        """The rows with a page that the account sees among ``identities``, each the app, the
        subject type and the id of a row, by that identity. A row of another app with the
        same type and id is not among them. One statement reads the rows of a record."""
        rows = {}
        for model in self.models_with_pages:
            ids = [
                int(row_id)
                for subject_app, subject_type, row_id in identities
                if (subject_app, subject_type) == (self.app.name, model.subject_type)
            ]
            if ids:
                statement = select(model).where(
                    model.is_visible_to(self.account), model.id.in_(ids)
                )
                for row in await self.session.scalars(statement):
                    rows[self.app.name, model.subject_type, str(row.id)] = row
        return rows

    async def list_rows_needing_attention(
        self,
    ) -> list[tuple[RecordRow, bool, datetime, str, str, str]]:
        """The rows that need the caller, longest wait first, and the rows that failed. Each has
        whether it needs the caller, since when, and the id, the kind and the state of its run.
        Only the work that gives a row its status counts. Skip a row whose question waits for
        someone else. Work can outlive a row, so include only rows that the caller can still
        open."""
        work = await self.select_attention(self.subject_types)
        since = case((work.c.needs_answer, work.c.input_requested_at), else_=work.c.updated_at)
        statement = select(
            work.c.subject_type,
            work.c.subject_id,
            work.c.needs_answer,
            since,
            work.c.run_id,
            work.c.kind,
            work.c.state,
        ).order_by(since, work.c.run_id)
        runs = (await self.session.execute(statement)).all()
        visible_rows = await self.get_rows_by_identity(
            [(self.app.name, subject_type, subject_id) for subject_type, subject_id, *_ in runs]
        )
        rows = []
        for subject_type, subject_id, *work_facts in runs:
            if row := visible_rows.get((self.app.name, subject_type, subject_id)):
                rows.append((row, *work_facts))
        return rows

    async def list_parent_links(self, row: RecordRow) -> list[ui.Link]:
        """Follow the row that lists ``row`` in a ``many`` field, then its owner, while
        each has a page. Stop at the first record with a list page. The first link
        opens that list. Each next link opens an owner row, outermost first."""
        owner = await row.get_owner()
        if owner and owner.has_page() and owner.is_visible_to(self.account):
            parents = await self.list_parent_links(owner)
            zone = ZoneInfo(Account.get_local_timezone(self.account))
            return [*parents, ui.Link(owner.get_title(zone), subject=owner)]
        if row.record.name in self.manifest.navigation_record_names:
            return [self.get_list_link(row.record)]
        return []
