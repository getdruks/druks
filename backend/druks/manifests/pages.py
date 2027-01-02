"""The pages that Druks makes for an App file."""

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
from .views import VIEWS, ListView, TableView


class RowsPage(AppPage):
    """A page with the rows of one record in ``view``, under the numbers of the app. Each
    kind gives its own ``title``, ``description`` and ``view``."""

    title: str
    description: str
    view: ListView

    def find_switch(self) -> ui.RadioField | None:
        """The switch between the views of the rows, on a page that has one."""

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
        if add and not has_one_question:
            # A missing service comes before the add that needs it.
            first = notices[0].controls[0] if notices and notices[0].controls else add
            first.tone = "primary"
        filters = []
        if (metrics or total) and (switch := self.find_switch()):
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
            controls=[add] if add and total else [],
            filters=filters,
            blocks=[*blocks, *connections.links],
            forms=self.forms.options,
            is_refreshed_with_dock=bool(self.view.is_refreshed_with_dock or metrics),
            **self.view.page_fields,
        )


class AppViewPage(RowsPage):
    """A view of the app over the rows of one record. As the home page of the app, it shows the
    description of the app when it has none."""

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
    """The list of ``record``. It opens the first of the ``views`` of the record unless ``view``
    names another, and a switch selects the view when the record has more than one. ``month`` is
    the month of a calendar. As the home page of the app, it shows the description of the app
    when the record has none."""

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
        shown = record.get_view(view)
        self.view = VIEWS[shown.kind](self, self.get_model(record.name), shown, month=month)

    def find_switch(self) -> ui.RadioField | None:
        return self.view.find_switch()


class AddPage(AppPage):
    """The page of the form that adds a row of the record of ``add``. It opens the list after
    the add."""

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
    """Declares the pages that Druks makes for the App file ``app``. The package of the app
    declares its own pages first, and Druks keeps each of them in place of the one that it
    makes at the same path."""

    def __init__(self, app: type[App]) -> None:
        self.app = app
        self.manifest: spec.App = app.manifest
        declared = app.page_routes.all()
        self.paths = {page.route: page for page in declared}
        self.claimed = {page.subject for page in declared if page.subject}

    async def read_page(self, kind: type[AppPage], *parts, **address) -> ui.Page:
        """The page for the caller of the request. ``parts`` say which page of the ``kind`` it
        is, and ``address`` holds what its address chooses."""
        session = db_session()
        account = await Account.get_current(session)
        return await kind(session, self.app, account, *parts, **address).read()

    def declare(self) -> None:
        """Declare Overview when the column has several entries or a person can start a
        workflow without a row. The home page of each other app is the one list or view of
        its column. Declare each app view and each record list. Each add form has a page, and a
        list opens a short form in a dialog. Put the lists and views in column order. A list
        and the home page or tab that shows it take the same view and month parameters. Then
        declare a row page for each record in ``manifest.records_with_pages``, which a page of
        the package that names the record as its ``subject`` replaces. Keep the navigation
        that the package gives the app."""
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
            return await self.read_page(AddPage, add)

        listing = self.declare_page(
            f"/{name}", f"list:{name}", record.get_label_plural(), self.make_list_page(record)
        )
        if add.has_form:
            label = record.action_label("Add")
            self.declare_page(f"/{name}/add", f"add:{name}", label, read_add)
        return listing

    def declare_row_pages(self, record: spec.Record) -> None:
        """Declare Overview of a row of ``record``, a tab for each list that it has, and the
        Activity tab."""
        model = RecordRow.get_class(self.app, record.name)
        if model in self.claimed:
            return

        async def read_activity(row_id: int) -> ui.Page:
            return await self.read_page(ActivityTab, record, row_id)

        name = model.subject_type
        row_page = ui.page(f"/{name}/{{row_id}}", label="Overview", subject=model)(
            self.name_page(name, self.make_row_page(record))
        )
        for field in record.fields:
            if field.lists_rows(self.manifest.records_by_name):
                row_page.child(f"/{field.name}", label=field.get_label())(
                    self.name_page(f"{name}.{field.name}", self.make_list_tab(record, field))
                )
        if self.manifest.has_activity(record):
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
        """The page function of the list of ``record``. Its address takes one of the
        kinds of view of the record, and the month of a calendar."""
        kinds = record.view_names

        async def read_list(
            view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(
                RecordListPage, record, view=view, month=month, is_home=is_home
            )

        return read_list

    def make_row_page(self, record: spec.Record) -> PageFunction:
        """The page function of Overview of a row of ``record``. Overview shows the only list
        of a record, so its address then takes what the address of that list takes."""
        records = self.manifest.records_by_name
        lists = [field for field in record.fields if field.lists_rows(records)]
        kinds = ("table",)
        if len(lists) == 1:
            kinds = records[lists[0].type].view_names

        async def read_row(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(RowOverview, record, row_id, view=view, month=month)

        return read_row

    def make_list_tab(self, record: spec.Record, field: spec.Field) -> PageFunction:
        """The page function of the tab for ``field``. Its address takes what the address
        of the list of that record takes."""
        kinds = self.manifest.records_by_name[field.type].view_names

        async def read_tab(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await self.read_page(ListTab, record, row_id, field, view=view, month=month)

        return read_tab


def discover(app: type[App]) -> list[ModuleType]:
    """Import the modules of the package of ``app``, as ``App.discover`` does, then
    declare the pages that Druks makes. The package declares its pages when Druks imports
    it, so Druks declares its own after. A second discover declares nothing."""
    modules = super(app, app).discover()
    PageDeclarer(app).declare()
    return modules
