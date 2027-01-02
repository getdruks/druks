from datetime import date
from types import ModuleType
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from druks import models, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.db import db_session
from druks.ui.page import PageFunction, PageRoute

from . import schemas, spec
from .app_page import AppPage
from .forms import Add, Connections
from .models import RecordRow
from .overview import OverviewPage, WorkflowsPage
from .row_pages import ActivityTab, ListTab, RowOverview
from .views import ListView, TableView


class RowsPage(AppPage):
    title: str
    description: str
    view: ListView

    def find_switch(self) -> ui.RadioField | None:
        """None for a page with no switch between views."""

    async def read(self) -> ui.Page:
        record = self.view.record
        add = await self.get_add_control(record)
        section = await self.view.read(add)
        total = self.view.total
        has_one_question = self.view.page_fields.get("question_count") == 1
        metrics = await self.get_app_metrics(drops_zeros=not total)
        adding = Add(self.app, record).entries if add else []
        connections = Connections(self.forms, record, adding=adding, on_list=True)
        await connections.read()
        notices = connections.notices
        # The shell draws the button of an only question as the main one.
        if add and not has_one_question:
            # A missing service comes before the add that needs it.
            main_control = notices[0].controls[0] if notices and notices[0].controls else add
            main_control.tone = "primary"
        filters = []
        has_content = metrics or total
        if has_content and (switch := self.find_switch()):
            filters.append(switch)
        blocks = [*notices]
        if total and len(section.blocks) > 1:
            # The questions stand above the numbers.
            blocks.append(section.blocks.pop(0))
        if metrics:
            blocks.append(metrics)
        blocks.insert(len(blocks) if total else len(notices), section)
        return schemas.ListPage(
            self.title,
            description=self.description,
            # With no row, the empty state holds the add.
            controls=[add] if add and total else [],
            filters=filters,
            blocks=[*blocks, *connections.links],
            forms=self.forms.options,
            is_refreshed_with_dock=bool(self.view.is_refreshed_with_dock or metrics),
            **self.view.page_fields,
        )


class AppViewPage(RowsPage):
    def __init__(
        self,
        session: AsyncSession,
        app: type[App],
        account: Account | None,
        view: spec.AppView,
        *,
        is_home: bool = False,
    ) -> None:
        super().__init__(session, app, account)
        self.title = view.get_label()
        self.description = view.description or (app.description if is_home else "")
        model = self.get_model(view.table.rows)
        self.view = TableView(self, model, spec.RecordView(table=view.table))


class RecordListPage(RowsPage):
    def __init__(
        self,
        session: AsyncSession,
        app: type[App],
        account: Account | None,
        record: spec.Record,
        *,
        view: str | None = None,
        month: date | None = None,
        is_home: bool = False,
    ) -> None:
        super().__init__(session, app, account)
        self.title = record.get_label_plural()
        self.description = record.description or (app.description if is_home else "")
        record_view = record.get_view(view)
        self.view = ListView.by_key[record_view.kind](
            self, self.get_model(record.name), record_view, month=month
        )

    def find_switch(self) -> ui.RadioField | None:
        return self.view.find_switch()


class RecordAddPage(AppPage):
    def __init__(
        self, session: AsyncSession, app: type[App], account: Account | None, add: Add
    ) -> None:
        super().__init__(session, app, account)
        self.add = add

    async def read(self) -> ui.Page:
        add = self.add
        link = self.get_list_link(add.record)
        action = ui.Action(
            label=add.record.action_label("Add"),
            operation=add.operation,
            tone="primary",
            link=link,
        )
        fields = await self.forms.list_fields(add.entries)
        return schemas.AddPage(
            add.title,
            description=add.record.description or "",
            parents=[link],
            blocks=[ui.Form(layout="inplace", fields=fields, action=action)],
            forms={add.operation: add.get_options(self.forms)},
            previews=add.previews,
        )


class PageDeclarer:
    """The package of the app declares its pages first. Druks keeps each of them in place of
    the page that it makes at the same path."""

    def __init__(self, app: type[App]) -> None:
        self.app = app
        self.manifest: spec.App = app.manifest
        declared = app.page_routes.all()
        self.paths = {page.route: page for page in declared}
        self.claimed = {page.subject for page in declared if page.subject}

    async def read_page(self, kind: type[AppPage], *parts, **address) -> ui.Page:
        session = db_session()
        account = await Account.get_current(session)
        return await kind(session, self.app, account, *parts, **address).read()

    def declare(self) -> None:
        app = self.app
        manifest = self.manifest
        records = manifest.records_by_name
        views = {view.name: view for view in manifest.views}
        navigation = []

        async def read_overview() -> ui.Page:
            return await self.read_page(OverviewPage)

        async def read_workflows() -> ui.Page:
            return await self.read_page(WorkflowsPage)

        if manifest.has_overview:
            overview = self.declare_page("/", "app:overview", "Overview", read_overview)
            navigation.append(overview.name)
        elif manifest.navigation_names:
            # The home page of an app with one list is that list. The switch and the
            # month controls change its address, so it takes the same parameters.
            [name] = manifest.navigation_names
            if name in records:
                home = self.make_list_page(records[name], is_home=True)
            else:
                home = self.make_view_page(views[name])
            app._get_home_page = staticmethod(home)
        else:
            app._get_home_page = staticmethod(read_workflows)
        pages = {
            name: self.declare_list(records[name]) for name in manifest.navigation_record_names
        }
        for name, view in views.items():
            read = self.make_view_page(view)
            pages[name] = self.declare_page(f"/{name}", f"view:{name}", view.get_label(), read)
        navigation.extend(pages[name].name for name in manifest.navigation_names)
        # The navigation that the class of the app gives itself stays.
        if "navigation" not in vars(app):
            app.navigation = navigation

        for record in manifest.records:
            if record.name in manifest.records_with_pages:
                self.declare_row_pages(record)

    def declare_page(self, path: str, name: str, label: str, read: PageFunction) -> PageRoute:
        if path in self.paths:
            return self.paths[path]
        return ui.page(path, label=label)(self.name_page(name, read))

    def name_page(self, name: str, read: PageFunction) -> PageFunction:
        # A page is named for its function, and Druks finds its app by its module.
        read.__name__ = name
        read.__module__ = self.app.package
        return read

    def declare_list(self, record: spec.Record) -> PageRoute:
        name = models.snake_name(record.name)
        add = Add(self.app, record)

        async def read_add() -> ui.Page:
            return await self.read_page(RecordAddPage, add)

        listing = self.declare_page(
            f"/{name}", f"list:{name}", record.get_label_plural(), self.make_list_page(record)
        )
        if add.has_form:
            label = record.action_label("Add")
            self.declare_page(f"/{name}/add", f"add:{name}", label, read_add)
        return listing

    def declare_row_pages(self, record: spec.Record) -> None:
        model = RecordRow.get_class(self.app, record.name)
        # A page of the package with this record as its ``subject`` is the page of its rows.
        if model in self.claimed:
            return
        name = model.subject_type
        row_page = ui.page(f"/{name}/{{row_id}}", label="Overview", subject=model)(
            self.name_page(name, self.make_row_page(record))
        )
        for field in record.fields:
            if field.lists_rows(self.manifest.records_by_name):
                row_page.child(f"/{field.name}", label=field.get_label())(
                    self.name_page(f"{name}.{field.name}", self.make_list_tab(record, field))
                )
        if not self.manifest.has_activity(record):
            return

        async def read_activity(row_id: int) -> ui.Page:
            return await self.read_page(ActivityTab, record, row_id)

        # The tab of a list with the name ``activity`` has the path ``/activity`` already.
        activity_path = "activity"
        if any(child.path == "/activity" for child in row_page.children):
            activity_path = "row-activity"
        row_page.child(f"/{activity_path}", label="Activity")(
            self.name_page(f"{name}.{activity_path}", read_activity)
        )

    def make_view_page(self, view: spec.AppView) -> PageFunction:
        async def read_view() -> ui.Page:
            return await self.read_page(AppViewPage, view, is_home=not self.manifest.has_overview)

        return read_view

    def make_list_page(self, record: spec.Record, *, is_home: bool = False) -> PageFunction:
        kinds = record.view_names

        async def read_list(
            view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(
                RecordListPage, record, view=view, month=month, is_home=is_home
            )

        return read_list

    def make_row_page(self, record: spec.Record) -> PageFunction:
        records = self.manifest.records_by_name
        lists = [field for field in record.fields if field.lists_rows(records)]
        # Overview can show the only list of a record, so its address takes the views of
        # that list.
        kinds = ("table",)
        if len(lists) == 1:
            kinds = records[lists[0].type].view_names

        async def read_row(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(RowOverview, record, row_id, view=view, month=month)

        return read_row

    def make_list_tab(self, record: spec.Record, field: spec.Field) -> PageFunction:
        kinds = self.manifest.records_by_name[field.type].view_names

        async def read_tab(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(ListTab, record, row_id, field, view=view, month=month)

        return read_tab


def discover(app: type[App]) -> list[ModuleType]:
    """A second call declares no new page."""
    # The loader puts this function on the class of the App file as its ``discover``, so
    # ``super`` starts after that class.
    modules = super(app, app).discover()
    # After the imports, which declare the pages of the package.
    PageDeclarer(app).declare()
    return modules
