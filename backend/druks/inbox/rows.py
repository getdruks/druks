"""The rows of App files that an item of the Inbox is about. A record of the file gives the
SQL, because the Inbox shows the rows of every app and holds the table class of none."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import (
    CTE,
    ColumnElement,
    Row,
    RowMapping,
    Select,
    TableClause,
    Text,
    cast,
    column,
    func,
    literal,
    null,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.records import AppRecord
from druks.manifests import spec
from druks.manifests.models import RecordRow
from druks.models import Base, Number, snake_name
from druks.secrets.models import VaultSecret

# A row names itself as Python reads its columns.
_COLUMN_TYPES = {"number": Number, "time": Base.type_annotation_map[datetime]}


class NamedRow(RecordRow):
    """A row of ``record`` that holds only ``values``, its columns in ``AppFileRows``. So it
    names itself by the same rule as a row of the table class. ``login`` is the name of the
    sign-in that is its key."""

    def __init__(
        self,
        record: spec.Record,
        records: dict[str, spec.Record],
        values: RowMapping,
        login: str | None,
    ) -> None:
        self.record = record
        self.records = records
        self.values = values
        self.login = login

    def read_value(self, name: str):
        return self.values[name]

    def key_text(self) -> str:
        return self.login or super().key_text()


class AppFileRows:
    """The rows that ``account`` sees in the tables of the App file of ``app``."""

    def __init__(self, app: AppRecord, catalog: Catalog, account: Account) -> None:
        self.app = app
        self.account = account
        self.pages = catalog.pages_of(app.name)
        self.services = catalog.services
        self.records = {record.name: record for record in app.manifest.records}
        self.subjects = {
            name: catalog.subjects[f"{app.name}.{snake_name(name)}"] for name in self.records
        }
        self.tables = {name: self._get_table(record) for name, record in self.records.items()}

    def _get_table(self, record: spec.Record) -> TableClause:
        """The columns that name a row and the row that lists it."""
        return self.subjects[record.name].get_table(
            *(column(owner.link_column) for owner in self._list_owners(record)),
            *(
                column(field.name, _COLUMN_TYPES.get(field.type))
                for field in record.stored_fields
                if field.title or field.key or field.type in ("text", "time") and not field.many
            ),
        )

    def _list_owners(self, record: spec.Record) -> list[spec.Record]:
        """The records whose rows can list a row of ``record``."""
        return [owner for owner in self.records.values() if owner.find_list_of(record)]

    def _get_list_link(self, record: spec.Record) -> ui.Link:
        """Open the page at the list path, also when the package declares it.
        The list stays open even when the caller sees only one row."""
        [page] = [page for page in self.pages if page.route == f"/{snake_name(record.name)}"]
        return ui.Link(page.label, page=page.name)

    def _get_list_path(self, record: spec.Record) -> ColumnElement:
        """The address of the list that shows a row of ``record``: its own, or else the one
        of the row that lists it."""
        if record.name in self.app.manifest.navigation_record_names:
            return literal(self._get_list_link(record).get_address(self.app.name, self.pages))
        row = self.tables[record.name]
        paths = []
        for owner in self._list_owners(record):
            parent = self.tables[owner.name]
            paths.append(
                select(self._get_list_path(owner))
                .where(parent.c.id == row.c[owner.link_column])
                .scalar_subquery()
            )
        return func.coalesce(*paths) if paths else null()

    def list_page_count_queries(self, waiting: CTE) -> list[Select]:
        """Count the distinct visible rows of ``waiting`` on each page of the app. Each
        question without a row page counts on the home page of the app."""
        home = f"/{self.app.name}"
        is_own = waiting.c.subject_app == self.app.name
        subject_types = [
            subject.subject_type for subject in self.subjects.values() if subject.has_page
        ]
        has_row_page = (
            waiting.c.subject_id.is_not(None) & is_own & waiting.c.subject_type.in_(subject_types)
        )
        counts = [
            select(literal(self.app.name), literal(home), func.count())
            .where(waiting.c.app == self.app.name, ~has_row_page)
            .having(func.count() > 0)
        ]
        for name, subject in self.subjects.items():
            if not subject.has_page:
                continue
            row = self.tables[name]
            page = func.coalesce(self._get_list_path(self.records[name]), home).label("page")
            rows = (
                select(row.c.id, page)
                .join(waiting, waiting.c.subject_id == cast(row.c.id, Text))
                .where(
                    subject.is_visible_to(row, self.account),
                    waiting.c.app == self.app.name,
                    is_own,
                    waiting.c.subject_type == subject.subject_type,
                )
                .subquery()
            )
            counts.append(
                select(
                    literal(self.app.name), rows.c.page, func.count(rows.c.id.distinct())
                ).group_by(rows.c.page)
            )
        return counts

    async def list_by_identity(
        self, session: AsyncSession, identities: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], tuple[spec.Record, RowMapping]]:
        """The visible rows with a page among ``identities``, each the app, the subject type
        and the id of a row, by that identity. A row of another app with the same type and
        id is not among them. One statement reads the rows of a record."""
        rows = {}
        for name, subject in self.subjects.items():
            ids = [
                int(row_id)
                for subject_app, subject_type, row_id in identities
                if (subject_app, subject_type) == (self.app.name, subject.subject_type)
            ]
            if subject.has_page and ids:
                row = self.tables[name]
                found = await session.execute(
                    select(row).where(subject.is_visible_to(row, self.account), row.c.id.in_(ids))
                )
                for values in found.mappings():
                    identity = (self.app.name, subject.subject_type, str(values["id"]))
                    rows[identity] = self.records[name], values
        return rows

    async def get_title(self, session: AsyncSession, record: spec.Record, row: RowMapping) -> str:
        """How a row names itself to the account, as ``RecordRow.get_title`` says."""
        login = None
        if self.subjects[record.name].owner.rule == "sign_in":
            key = record.key_field
            sign_in = await session.get(VaultSecret, row[key.name])
            login = self.services[key.type].auth.get_login(sign_in.identity) or "Account removed"
        zone = ZoneInfo(Account.get_local_timezone(self.account))
        return NamedRow(record, self.records, row, login).get_title(zone)

    async def list_parent_links(
        self, session: AsyncSession, record: spec.Record, row: RowMapping
    ) -> list[ui.Link]:
        """Follow the row that lists ``row`` in a ``many`` field, then its owner, while
        each has a page. Stop at the first record with a list page. The first link
        opens that list. Each next link opens an owner row, outermost first."""
        for owner in self._list_owners(record):
            if not (owner_id := row[owner.link_column]):
                continue
            subject = self.subjects[owner.name]
            if not subject.has_page:
                break
            table = self.tables[owner.name]
            found = await session.execute(
                select(table).where(
                    table.c.id == owner_id, subject.is_visible_to(table, self.account)
                )
            )
            owner_row = found.mappings().one_or_none()
            if not owner_row:
                break
            link = ui.Link(
                await self.get_title(session, owner, owner_row),
                subject={
                    "subject_app": self.app.name,
                    "subject_type": subject.subject_type,
                    "subject_id": str(owner_id),
                },
            )
            return [*await self.list_parent_links(session, owner, owner_row), link]
        if record.name in self.app.manifest.navigation_record_names:
            return [self._get_list_link(record)]
        return []


async def list_subject_fields(
    session: AsyncSession, runs: Sequence[Row], account: Account
) -> list[dict]:
    """What an item of the Inbox shows of the row of each of ``runs``: its title, its
    identity and the links to its parents. A row of an App file can change or disappear, or
    be one that ``account`` cannot see. Such a row gives no title and no identity, so the
    item opens the run."""
    catalog = await Catalog.current(session)
    identities = defaultdict(list)
    for run in runs:
        app = catalog.workflows[run.kind].app
        if app and run.subject_id and catalog.apps[app].has_app_file:
            identities[app].append((run.subject_app, run.subject_type, run.subject_id))
    app_files = {name: AppFileRows(catalog.apps[name], catalog, account) for name in identities}
    rows = {
        name: await app_files[name].list_by_identity(session, found)
        for name, found in identities.items()
    }
    fields = []
    for run in runs:
        subject = {
            "title": None,
            "subject_app": None,
            "subject_type": None,
            "subject_id": None,
            "parents": [],
        }
        shown = {
            "subject_app": run.subject_app,
            "subject_type": run.subject_type,
            "subject_id": run.subject_id,
        }
        identity = (run.subject_app, run.subject_type, run.subject_id)
        app = catalog.workflows[run.kind].app
        if run.subject_id and app not in rows:
            subject |= {**shown, "title": run.subject_key}
        elif run.subject_id and identity in rows[app]:
            record, row = rows[app][identity]
            subject |= {
                **shown,
                "title": await app_files[app].get_title(session, record, row),
                "parents": await app_files[app].list_parent_links(session, record, row),
            }
        fields.append(subject)
    return fields
