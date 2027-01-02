"""The forms of a page: one field for each value of the body of an add, an edit or a start."""

import dataclasses
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from druks import models, ui
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps import App
from druks.services import Service

from . import actions, schemas, spec
from .cells import Clock, FieldColumn, get_title_line
from .datastructures import BodyEntry
from .models import RecordRow, list_users


def sort_options(options: Iterable[ui.Option]) -> list[ui.Option]:
    return sorted(options, key=lambda option: option.label.casefold())


def needs_page(entries: Sequence[BodyEntry], records: dict[str, spec.Record]) -> bool:
    """Whether a form of ``entries`` needs the room of a page of its own."""
    return len(entries) > 10 or any(
        entry.declaration.type == "markdown" or entry.declaration.list_row_columns(records)
        for entry in entries
    )


class FormFields:
    """Makes the fields of the forms that ``account`` fills in on a page of ``app``. A
    Workflow file has no app and no records. ``options`` holds what the shell needs to draw
    each form of the page, by its operation."""

    def __init__(
        self, session: AsyncSession, account: Account | None, app: type[App] | None = None
    ) -> None:
        self.session = session
        self.account = account
        self.app = app
        self.records: dict[str, spec.Record] = app.manifest.records_by_name if app else {}
        self.clock = Clock(ZoneInfo(Account.get_local_timezone(account)))
        self.options: dict[str, schemas.FormOptions] = {}

    async def list_fields(self, entries: Sequence[BodyEntry]) -> list[ui.Field]:
        return [await self.get_field(entry) for entry in entries]

    async def get_field(self, entry: BodyEntry, link: ui.Link | None = None) -> ui.Field:
        """The field for ``entry``, which starts with the ``default`` of the entry. A link to a
        row is a select of the titles of the rows, and ``link`` opens the page of the row that
        it starts with. A user is a select of the usernames of ``list_users``, a sign-in is a
        select of the sign-ins of the caller, a service that lists accounts is a select of the
        names of its accounts and a file is an upload. Lists of agents and accounts use
        checkboxes. Other lists take one value per line. A value that holds rows is a table."""
        shared = {
            "name": entry.name,
            "label": entry.label,
            "help_text": entry.get_help_text(),
            "is_required": entry.is_required,
        }
        if columns := entry.list_columns(self.records):
            rows = entry.declaration.list_items(entry.default)
            return ui.RowsField(
                **shared,
                fields=await self.list_fields(columns),
                value=[row for row in rows or [] if row],
                max_rows=entry.declaration.max_items,
                is_many=entry.declaration.many,
            )
        field_type = entry.declaration.get_type(self.records)
        return await field_type.get_form_field(self, entry, shared, link)

    async def load_columns(
        self, model: type[RecordRow], names: Iterable[str], rows: Sequence[RecordRow]
    ) -> dict[str, FieldColumn]:
        """What writes the cells of ``rows``, for each of the fields ``names`` of ``model``."""
        fields = model.record.fields_by_name
        columns = {name: FieldColumn(model, fields[name], self.clock) for name in names}
        for column in columns.values():
            await column.load(self.session, rows, self.account)
        return columns

    async def list_row_fields(
        self, entries: Sequence[BodyEntry], columns: dict[str, FieldColumn], row: RecordRow
    ) -> list[ui.Field]:
        """The field for each of ``entries``, which starts with the value of ``row``, or else
        with the default of the entry. ``columns`` loaded ``row``. The option of a linked row
        links to the page of that row, when it has one."""
        fields = []
        for entry in entries:
            if entry.declaration.lists_rows(self.records):
                value, link = await self._list_listed_rows(entry, row), None
            else:
                value, link = columns[entry.name].get_form_value(row)
            if value not in (None, "", []):
                entry = dataclasses.replace(entry, default=value)
            fields.append(await self.get_field(entry, link))
        return fields

    async def _list_listed_rows(self, entry: BodyEntry, row: RecordRow) -> list[dict]:
        """The rows that ``row`` lists in ``entry``, as a table of a form holds them."""
        listed = row.get_model(entry.declaration.type)
        visible = listed.get_visible_rows(self.account, row)
        statement = select(aliased(listed, visible)).order_by(visible.c.id)
        rows = (await self.session.scalars(statement)).all()
        entries = entry.list_columns(self.records)
        columns = await self.load_columns(listed, [each.name for each in entries], rows)
        values = []
        for each in rows:
            fields = await self.list_row_fields(entries, columns, each)
            values.append({field.name: field.value for field in fields})
        return values

    def get_choice_field(
        self, entry: BodyEntry, shared: dict, options: list[ui.Option]
    ) -> ui.Field:
        """One of ``options``, or with ``many`` a checkbox for each."""
        if entry.declaration.many:
            return ui.MultiSelectField(**shared, options=options, value=entry.default or [])
        return ui.SelectField(**shared, options=options, value=entry.default or "")

    def list_choice_options(self, choices: Sequence[str]) -> list[ui.Option]:
        return [ui.Option(spec.choice_label(choice), value=choice) for choice in choices]

    async def list_agent_options(self, slugs: Sequence[str]) -> list[ui.Option]:
        """Each public agent, or with ``slugs`` only those."""
        agents = await Agent.list_public(self.session)
        return sort_options(
            ui.Option(agent.name, value=agent.slug)
            for agent in agents
            if not slugs or agent.slug in slugs
        )

    async def list_user_options(self) -> list[ui.Option]:
        users = await list_users(self.session, self.app)
        return sort_options(ui.Option(user.username, value=user.username) for user in users)

    def list_account_options(self, names: dict[str, str]) -> list[ui.Option]:
        """The accounts at a service, whose ``names`` stand by their ids. A number tells two
        accounts with the same name apart."""
        options = sort_options(ui.Option(name, value=ident) for ident, name in names.items())
        totals = Counter(names.values())
        seen = Counter()
        for option in options:
            name = option.label
            if totals[name] > 1:
                seen[name] += 1
                option.label = f"{name} · {seen[name]}"
        return options

    async def list_sign_in_options(self, service: type[Service]) -> list[ui.Option]:
        """The live sign-ins of the account to ``service``. A body takes the login of a
        sign-in, so a sign-in with no login is no option."""
        connections = await service.list_for_account(self.account)
        return sort_options(
            ui.Option(connection.login, value=connection.login)
            for connection in connections
            if connection.login
        )

    async def list_row_options(
        self, record: spec.Record, key: str | None, link: ui.Link | None
    ) -> list[ui.Option]:
        """Each row of ``record`` that the account sees. A title that two rows have gets the
        line or the key of its row. ``link`` opens the page of the row with the key ``key``."""
        model = RecordRow.get_class(self.app, record.name)
        visible = model.get_visible_rows(self.account)
        statement = select(aliased(model, visible)).order_by(visible.c.id)
        rows = (await self.session.scalars(statement)).all()
        titles = {row.id: row.get_title(self.clock.zone) for row in rows}
        totals = Counter(titles.values())
        repeated = [row for row in rows if totals[titles[row.id]] > 1]
        values = await model.get_row_values(
            self.session, repeated, self.account, record.counted_fields
        )
        options = []
        for row in rows:
            title = titles[row.id]
            row_key = str(row.read_value(record.key_field.name))
            if row.id in values:
                line = await get_title_line(row, values[row.id], self.clock)
                title = f"{title} · {line or row_key}"
            option = ui.Option(title, value=row_key)
            if row_key == key:
                option.link = link
            options.append(option)
        return sort_options(options)

    def get_input_options(self, entries: Sequence[BodyEntry]) -> dict[str, schemas.InputOptions]:
        """What the shell needs to draw the field of each of ``entries``, by its name."""
        options = {}
        for entry in entries:
            declaration = entry.declaration
            options[entry.name] = schemas.InputOptions(
                many=declaration.many,
                max_length=declaration.max_length,
                max_items=declaration.max_items,
                minimum=declaration.minimum,
                maximum=declaration.maximum,
                columns=self.get_input_options(entry.list_columns(self.records)),
                **declaration.get_type(self.records).get_input_options(self),
            )
        return options

    def find_add_link(self, record: spec.Record) -> ui.Link | None:
        """The page that adds a row of ``record``, when the record has a list in the column."""
        pages = {page.route: page for page in self.app.page_routes.all()}
        page = pages.get(f"/{models.snake_name(record.name)}/add")
        if page and record.name in self.app.manifest.navigation_record_names:
            return ui.Link(record.action_label("Add"), page=page.name, icon="plus")

    def get_connect_url(self, service: type[Service]) -> str:
        """Where the account signs in to ``service``. A Workflow file has no such page."""
        return getattr(self.app, service.slug).connect_url if self.app else ""

    def get_install_url(self) -> str:
        """Where the account connects a service for everyone, which only an admin can."""
        return "/settings/connections" if self.account and self.account.is_admin else ""


class Add:
    """The add of a row of ``record``, a record of the App file ``app``, as its forms show
    it, with a field for each value of its body. On the page of ``owner`` the new row goes in
    the list of ``owner``, and the form has no field for that link. A record with ``saves``
    has no add, and neither has a record that no workflow works on."""

    def __init__(self, app: type[App], record: spec.Record, owner: RecordRow | None = None) -> None:
        manifest = app.manifest
        self.manifest = manifest
        self.record = record
        self.owner = owner
        self.title = f"Add {record.get_label()}"
        self.operation = actions.get_record_operation("add", record)
        self.entries = actions.list_add_entries(record, manifest, manifest.records_by_name)
        self.owner_link = self._find_owner_link()
        self.entries = [entry for entry in self.entries if entry.name != self.owner_link]

    def _find_owner_link(self) -> str | None:
        if not self.owner:
            return
        names = {entry.name for entry in self.entries}
        links = [
            field.name
            for field in self.record.fields
            if field.type == self.owner.record.name and not field.many and field.name in names
        ]
        if links:
            # With two links to the owner, the add takes the list from the last one.
            return links[-1]

    @property
    def previews(self) -> list[dict]:
        """What the page draws beside the form, as ``schemas.AddPage`` says."""
        names = {entry.name for entry in self.entries}
        return [
            {"service": field.type, "field": field.name, "inputs": field.preview}
            for field in self.record.fields
            if field.preview and field.name in names
        ]

    @property
    def needs_page(self) -> bool:
        """Whether the form opens on a page. The drawing of each account needs the room
        beside the form."""
        return bool(self.previews) or needs_page(self.entries, self.manifest.records_by_name)

    @property
    def has_form(self) -> bool:
        """Whether a form can hold the add. A form cannot give rows inside a row, and one
        that leaves out a value would make an add that fails. On the page of ``owner``, a new
        row that ``owner`` does not list has no form."""
        if "add" not in self.manifest.list_record_actions(self.record):
            return False
        if self.owner and not self.owner_link:
            return False
        records = self.manifest.records_by_name
        return not any(entry.holds_rows_in_a_row(records) for entry in self.entries)

    async def get_action(self, forms: FormFields) -> ui.Action:
        arguments = {}
        if self.owner:
            key = self.owner.read_value(self.owner.record.key_field.name)
            arguments = {self.owner_link: key}
        forms.options[self.operation] = self.get_options(forms)
        return ui.Action(
            label=self.record.action_label("Add"),
            icon="plus",
            operation=self.operation,
            fields=await forms.list_fields(self.entries),
            arguments=arguments,
        )

    def get_options(self, forms: FormFields) -> schemas.FormOptions:
        labels = [
            f"“{workflow.get_label()}”"
            for workflow in self.manifest.workflows
            if workflow.record == self.record.name
            and workflow.runs.on_record_add
            and any(step.ask for step in workflow.steps)
        ]
        options = schemas.FormOptions(
            kind="add",
            title=self.title,
            singular=self.record.get_label(),
            description=self.record.description or "",
            inputs=forms.get_input_options(self.entries),
            page=self.needs_page,
        )
        if labels:
            options.after = f"Adding it also starts {' and '.join(labels)}."
        if self.owner:
            options.owner = self.owner.get_title(forms.clock.zone)
        return options


class StartForms:
    """The forms that start ``workflows``, one for each workflow whose start a form can hold,
    on ``row`` or on no row. ``for_chat`` holds the other ones: a form cannot give rows inside
    a row."""

    def __init__(
        self,
        forms: FormFields,
        workflows: Sequence[spec.AppWorkflow],
        row: RecordRow | None = None,
    ) -> None:
        self.forms = forms
        self.row = row
        self.starts: list[tuple[spec.AppWorkflow, list[BodyEntry]]] = []
        self.for_chat: list[spec.AppWorkflow] = []
        for workflow in workflows:
            entries = actions.list_start_entries(workflow, forms.records)
            if any(entry.holds_rows_in_a_row(forms.records) for entry in entries):
                self.for_chat.append(workflow)
            else:
                self.starts.append((workflow, entries))

    async def list_actions(self) -> list[ui.Action]:
        """One action for each form. Each shows the label of its workflow. Only a single
        workflow with no label gets "Start" before its name."""
        arguments = {}
        if self.row:
            arguments = {"row_id": str(self.row.id)}
        listed = []
        for workflow, entries in self.starts:
            label = workflow.get_label()
            if len(self.starts) == 1:
                label = workflow.get_start_label()
            operation = actions.get_start_operation(workflow)
            self.forms.options[operation] = self._get_options(workflow, entries)
            listed.append(
                ui.Action(
                    label=label,
                    operation=operation,
                    arguments=arguments,
                    fields=await self._list_fields(workflow, entries),
                )
            )
        return listed

    async def _list_fields(
        self, workflow: spec.AppWorkflow, entries: Sequence[BodyEntry]
    ) -> list[ui.Field]:
        """An input named like a field of the row starts with the value of the row, or else
        with its own default."""
        declared = {entry.name: entry.default for entry in workflow.inputs}
        columns = {}
        if self.row:
            names = [
                entry.name for entry in entries if entry.name in self.row.record.fields_by_name
            ]
            columns = await self.forms.load_columns(type(self.row), names, [self.row])
        fields = []
        for entry in entries:
            if entry.name in columns:
                entry = dataclasses.replace(entry, default=declared[entry.name])
                [field] = await self.forms.list_row_fields([entry], columns, self.row)
            else:
                field = await self.forms.get_field(entry)
            if entry.name in workflow.needs and field.field != "checkbox":
                field.is_required = True
            fields.append(field)
        return fields

    def _get_options(
        self, workflow: spec.AppWorkflow, entries: Sequence[BodyEntry]
    ) -> schemas.FormOptions:
        options = schemas.FormOptions(
            kind="start",
            title=workflow.get_label(),
            description=workflow.description or "",
            after=self._get_question_line(workflow),
            inputs=self.forms.get_input_options(entries),
            page=needs_page(entries, self.forms.records),
        )
        if self.row:
            options.owner = self.row.get_title(self.forms.clock.zone)
            for name in options.inputs.keys() & self.row.record.fields_by_name.keys():
                options.inputs[name].from_row = True
        return options

    def _get_question_line(self, workflow: spec.AppWorkflow) -> str:
        """What ``workflow`` asks a person before it finishes."""
        ask = next((step for step in workflow.steps if step.ask), None)
        if not ask:
            return ""
        app = self.forms.app
        declarations = {
            giver.name: giver for giver in app.workflows.get(f"{app.name}.{workflow.name}").givers
        }
        if self.row:
            declarations |= self.row.record.fields_by_name
        labels = spec.join_labels(
            [
                declarations[name].get_label() if name in declarations else spec.make_label(name)
                for name in ask.ask
            ]
        )
        verb = "to approve" if ask.approves else "about"
        return f"You will be asked {verb} the {labels} before it finishes."


class Connections:
    """The services that a page of an app needs an account at, for the rows of ``record``,
    for ``starts`` and for the values of ``adding``. ``links`` go beside the facts of the
    page and ``notices`` above them. ``disabled`` says why each start cannot run yet, by its
    operation. A person signs in directly, and only an admin can install a service."""

    def __init__(
        self,
        forms: FormFields,
        record: spec.Record | None,
        starts: StartForms | None = None,
        *,
        adding: Sequence[BodyEntry] = (),
        on_list: bool = False,
    ) -> None:
        self.forms = forms
        self.record = record
        self.on_list = on_list
        self.links: list[ui.Block] = []
        self.notices: list[ui.Callout] = []
        self.disabled: dict[str, str] = {}
        self.declarations: dict[str | None, spec.Entry] = {}
        self.required: set[str | None] = set()
        self.workflows = defaultdict(list)
        if record:
            self.declarations = {field.type: field for field in record.fields}
            self.required = {field.type for field in record.fields if field.key or field.preview}
        for entry in adding:
            self.declarations.setdefault(entry.declaration.type, entry.declaration)
            if entry.is_required:
                self.required.add(entry.declaration.type)
        for workflow, entries in starts.starts if starts else []:
            for entry in entries:
                self.declarations.setdefault(entry.declaration.type, entry.declaration)
                if entry.is_required:
                    self.workflows[entry.declaration.type].append(workflow)

    async def read(self) -> None:
        for declaration in self.declarations.values():
            service = declaration.find_sign_in_service()
            if service:
                if await service.list_for_account(self.forms.account):
                    self._add_connected(service)
                    continue
                url = self.forms.get_connect_url(service)
                controls = [ui.Link(f"Connect {service.title}", url=url)]
                install = ""
            else:
                service = declaration.find_account_service()
                if not service or await service.list_granted_accounts():
                    continue
                controls = []
                install = f"Ask an admin to connect {service.title}."
                if url := self.forms.get_install_url():
                    controls = [ui.Link("Open Connections", url=url)]
                    install = f"Install {service.title} in Settings → Connections."
            self._add_missing(declaration, service, controls, install)

    def _add_connected(self, service: type[Service]) -> None:
        url = self.forms.get_connect_url(service)
        if not self.record:
            self.links.append(ui.Link(f"Connect a {service.title} sign-in", url=url))
        elif not self.on_list:
            self.links.append(ui.Text(f"{service.title} is connected."))
            self.links.append(ui.Link("Connect another account", url=url))

    def _add_missing(
        self,
        declaration: spec.Entry,
        service: type[Service],
        controls: list[ui.Link],
        install: str,
    ) -> None:
        """Say that nobody connected ``service``, which ``declaration`` needs. ``install`` says
        who connects a service that a person does not sign in to."""
        workflows = self.workflows[declaration.type]
        label = declaration.get_label()
        if workflows:
            reason = f"“{workflows[0].get_label()}” cannot start until you connect it."
        elif declaration.type in self.required:
            reason = f"You cannot choose “{label}” until you connect it."
        else:
            # The page of a row already shows a field of the row as "Not connected".
            is_shown = self.record and declaration.name in self.record.fields_by_name
            if self.on_list or not is_shown:
                self.links.append(ui.Text(f"{label}: Not connected"))
            if not controls:
                self.links.append(ui.Text(install))
            self.links.extend(controls)
            return
        for workflow in workflows:
            self.disabled[actions.get_start_operation(workflow)] = "Not connected"
        self.notices.append(
            ui.Callout(
                f"{reason} {install}".strip(),
                title=f"{service.title} is not connected",
                tone="warning",
                controls=controls,
            )
        )
